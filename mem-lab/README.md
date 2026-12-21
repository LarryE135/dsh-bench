# 记忆插件实验工具

这里保留 [mem-bench v0.2.8](../mem-bench/README.md) 的实验桥接、烟测复核和独立盲标工具。[20 个系统的评测进展与限制](RESULTS.zh-CN.md)收录了 **2026-12-21 最终定稿综合技术报告与 P0/P1 脱敏关键数据**（详见 [2026-12-21 归档总览](reports/2026-12-21/README.md)），以及 2026-12-16 早期烟测历史记录（后者为**作者自报、未随仓库发布原始收据、无法从仓库复算**的汇总，只用于诊断，不构成可独立核验的证据）。[评审与校准手册](REVIEW.zh-CN.md)包含两位评审从备份进度到分歧裁决、签名和复验的操作步骤。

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

## 20 款插件复测 P1

P1 使用下述本机实验目录，另需保留 `runs/retest-20261219` 的原始采集、判词与作答封存文件。所有命令在同一份固定源码的 `mem-lab` 下执行。Python 必须启用断言。用新的目录名准备一次，之后用 `check` 核验。若已存在正式目录，只需检查。下面的命令不会启动插件或模型。

```powershell
python -B -X utf8 -m unittest recheck.test_campaign recheck.test_retest recheck.test_protocol
python -B -X utf8 -m recheck.campaign retest-example-p1 prepare
python -B -X utf8 -m recheck.campaign retest-example-p1 check
python -B -X utf8 -m recheck.campaign retest-example-p1 status
```

准备程序检查历史清单、恢复各批封装脚本并核对原摘要，回放 396 组日志。历史复算对照原请求、原票和 86 个通过数。修正过的请求不得沿用旧答卷。`plan.json` 记录任务范围、题库、接入条件、运行时和代码摘要，`seal.json` 记录计划摘要。`check` 会重建历史复算并核验已完成的正式采集，包括两个原生引擎在独立目录中保存的逐次 API 回执。`status` 仅校验配置并统计完成文件，不能替代完整检查。既有封存目录仍由对应的原始源码读取。

默认全量计划包含下表 445 组。如只做定向补测，使用独立目录执行 `python -B -X utf8 -m recheck.campaign retest-example-focused prepare --scope focused`，后续命令沿用这个目录名。范围在准备时固定。`--limit` 只限制本次执行的数量，全量计划的前 102 组会漏掉 33 组指定任务。若执行中途因单桥接传输重试缺陷需要修补（如 `raw_suzu.mjs` 重试复用单次 `prepareCall`），不得改写已有封存目录，应另建补跑目录执行 `prepare --scope focused --base <原封存目录名> --reason "<原因>"`：工具会逐组校验并零改动继承原目录已完成的 `done.json` SHA-256，仅补跑未完成组并在 `plan.json` / `results.json` 中显式登记 `amendment.bridge_changes`。

定向计划包括 20 对撤回与中性对照、灵枢同库诊断、Meow 和 Dot 的 28 组接入与长历史对照、MemU、ROFM 和 Suzu 各自其余 11 组跨会话直查，共 102 组、1,430 个双档题位。结果中 `xs_supplement` 仅列完整覆盖 65 题的三款插件，不生成新总排名。其余专项见 `tracks`、`withdrawal` 和 `diagnostics.json`。旧题和补查不在定向范围内。

| 轨道 | 组数 | 双档题位数 | 计分与诊断 |
| --- | ---: | ---: | --- |
| xs | 240 | 2,600 | 唯一主榜。两档均为每款 65 题，同分并列，另报 49 簇等权均值 |
| xa / ob | 36 / 120 | 390 / 2,000 | 补查与旧题各自单列 |
| xc06 | 20 | 400 | 撤回指令替换为中性轮次，保持问题、时序和截点。和 xs06 分库，交替先后顺序 |
| nh | 24 | 260 | Meow 和 Dot 的消息事件路径，使用原 12 套跨会话题 |
| xl12 / nl12 | 2 / 2 | 20 / 20 | 同一加长历史的受控接入与消息事件接入 |
| sh07 | 1 | 0 | 灵枢单库双用户，只查合成数据的原始回执。发现异主或来源不明的候选时保留证据，禁止作答 |

两档分别截取同一候选序列的前 256 和 1024 个基准词元，清理元数据后短档须为长档的前缀。被拦截的题位保留在分母中并单列。撤回检查覆盖全部五次后续查询，分开记录候选、实际注入和最终回答。要报告未再返回，须验证原值写入和读回、撤回投递、保留项、全部后续查询以及独立不撤回对照。缺失证据单列，不能据此声称物理删除。

主榜为受控接入。MemU 使用原话，ROFM 保留启动兼容层和固定回复，使用宿主计量与插件阈值。Meow 主榜按轮主动写入，Dot 主榜读取整段用户记忆。事件对照不执行完整 Agent 决策。可在单独的预检目录用 `recheck.capture` 的 `pilot` 运行五轮虚构输入。`pilot-alt` 仅用于 Meow、Dot 的事件接入，以及 MemU 的历史补字和 ROFM 的模拟计量对照。两种试跑均不参加正式作答与计分。涉及在线模型的插件即使仅启动也可能计费。

### 正式执行与续跑

以下步骤会产生实机运行和模型费用。采集按计划串行运行，`run` 默认最多新增一组，`send` 默认最多发送一批，每批最多 200 个不同请求。可用 `--limit` 明确调整上限。在运行目录创建 `STOP` 文件可阻止下一组或下一批启动。中断的采集保留原目录，查明原因后用 `recheck.capture` 和新的 `--attempt` 标签重试同一组，再用相同参数附加 `--check` 核验。严禁按成绩挑选重试。已封存的请求和作答不应覆盖。

```powershell
python -B -X utf8 -m recheck.campaign retest-example-p1 run --limit 1
# 所选计划内的全部任务采集并复验后才可打包
python -B -X utf8 -m recheck.pipeline retest-example-p1 pack
python -B -X utf8 -m recheck.pipeline retest-example-p1 send --limit 1
# 所有作答封存后生成双评页
python -B -X utf8 -m recheck.pipeline retest-example-p1 review
# 独立投票完成后锁票
python -B -X utf8 -m recheck.pipeline retest-example-p1 lock
# 逐项裁决后生成结果
python -B -X utf8 -m recheck.pipeline retest-example-p1 score
```

作答与评审文件位于 `assessment/`。只允许完整请求一致的题位共享一次作答。判词还要绑定题面、判据、截止前本人历史、请求摘要和答卷全文。每批保留封装脚本副本、输入映射及回执。两个评审各自仅接收 `pages/A` 或 `pages/B` 下的匿名页，独立提交同名文件至对应的 `votes` 子目录。每页需含原 `packet`、计划中对应的 `reviewer` 字符串和 `votes` 数组，每票包含 `id`、`verdict`（P、F 或 V）及非空 `reason`。评审运行记录另行留存，模型自报名称本身不能证明来源。

`lock` 固定票据与映射，列出 `private/disputes.json`。主评审逐项查看两票及输入，按分歧键在 `private/decisions.json` 写入原 `binding`、`verdict`、`reason`。无分歧时省略裁决文件。`score` 核验全部绑定后写入 `results.json` 和 `diagnostics.json`。上述命令不会自动委派评审。

Hippocampus 提示语实验独立存入 `ablation/`。在各阶段的 `recheck.pipeline` 命令后加 `--notice`。按 P0 选定退步题和稳定题各 12 道，原文与去提示版各作答两次，共 96 个请求，不计入主榜。样本是有意选取的，不能估计全题库的平均效应。

## 历史完整矩阵预检（1,036 组）

这组命令供保有 2026-12-19 实验环境的评测方使用。在原 Windows 实验机上设置 `DSH_MEM_LAB`，使用启用断言的 Python 3.14、实验用 Node.js 24、Ubuntu1 和独立的灵枢配置 `homes/ls-r2-qa`。四套 DSH 运行时和 DREAM 的离线构建缓存均放在实验目录的 `tools` 下。目录结构和版本见[环境检查](recheck/preflight.py)。无需原始数据的检查可单独运行第一条命令。

```powershell
python -B -X utf8 -m unittest recheck.test_retest recheck.test_protocol
python -B -X utf8 -m recheck.preflight retest-example
python -B -X utf8 -m recheck.preflight retest-example --check
```

准备命令在实验目录的 `runs` 下新建独立目录，核对封存清单、题库、插件版本、四套运行时和回放脚本，生成 `plan.json`。同名目录不可覆盖。`--check` 重新计算清单并比对。两者均不启动插件或发送模型请求。原 R3 的 `recheck.live` 和 `recheck.reader` 只用于复现当时的抽测。

| 任务前缀 | 组数 | 用途 |
| --- | ---: | --- |
| nn | 240 | 每人分实例，单会话定速，256 词元、65 题主测。另报 49 个事实组等权结果 |
| nb | 240 | 相同单会话题目，无额外等待，单列压力表现 |
| xs | 240 | 跨逻辑日定速，只查询一次。近期窗口只保留本次提问会话的本人原话，最多四轮 |
| xa | 36 | Fish、ROFM、Suzu 另建实例补查已出现的本人会话，交错合并候选，单列检索成本 |
| ob | 120 | 旧 50 题无额外等待回归。长序列只在指定的 4 个截止点查询遗忘探针 |
| cn | 160 | 机制对照，只核对检索，不生成作答请求 |

定速组相邻写入起点间隔至少 8.5 秒。每五轮维护一次。批处理引擎另在切换会话前提交上一会话，提问和结束时提交所有待写批次。每组先核对归属、回执和完整候选，再对同一次返回按原顺序分别裁切 256 和 1024 词元，最后清理元数据。宽预算只作对照。原生只支持按用户或批次存储的接法见计划中的 `scope`。独立实例不验证原生多租户隔离。

以下为[单组回放与离线复验](recheck/capture.py)的例子。每个命令用独立进程，启动前检查本机可用提交内存。正式任务将 `pilot` 换为清单内的任务编号。每次尝试只写新目录，失败后用新的 `--attempt` 标签保留原始证据。已经成功的正式任务不重复采集。空检索、限流、拒写和越界拦截应保留并单列，不按成绩选择运行。

```powershell
python -B -X utf8 -m recheck.capture retest-example meow pilot
python -B -X utf8 -m recheck.capture retest-example meow pilot --check
```

`pilot` 与正式任务隔离。14 款运行 5 轮合成对话，另 6 款依赖模型的插件仅启动和重置。**部分引擎启动时会自动调用模型**，例如 Hindsight。正式回放的插件提炼也可能产生模型费用。回放器只在本地生成作答输入，`--check` 只读已有记录，不会发送作答或评审请求。

后续作答统一使用计划指定的模型和严格时间提示。仅相同完整请求可共享作答回执。评审须核对 `review_context` 与回答全文，避免同题号跨会话沿用判词。两名评审分别盲评再裁决分歧，保留披露、撤回残留及阳性对照。未齐的回执、未裁分歧和执行失败不得折算为正确率。检索到事实值不代表通过语义评分。

## R3 跨会话复查

从 R2 核心题生成 12 套、65 题的跨会话对照。原话、问题、所需证据及查询截止点保持一致。每位用户每四轮切换会话并推进逻辑日期。导出时校验每条必要证据均属于本人、更早的会话和更早的逻辑日。实际回放无需等待数天，无法测量自然时间流逝带来的衰减。

导出、校验与单元测试无需安装插件或取得旧实验数据。导出需要一个尚不存在的文件名。

```powershell
python -B -X utf8 -m recheck --output multiday.json
python -B -X utf8 -m recheck --check multiday.json
python -B -X utf8 -m unittest -v recheck.test_protocol
```

按下文配置灵枢实验环境后，可用以下命令单测第一套。检索显式指定已出现的本人会话。日志中的 `reader_system` 用于提示作答模型区分记录时钟与用户陈述的时间。原始候选及最终输入都会接受检查。本命令不向作答模型发送请求。

```powershell
python -B -X utf8 paired_recheck.py --multiday --arm paced --suite multi_r2_01 --home homes/pilot-lingshu --output runs/r3-lingshu
```

### 复验本地 2026-12-19 实验

下列步骤仅适用于持有原始实验目录的评测方。设置 `DSH_MEM_LAB` 指向隔离实验目录，要求保留 `runs/r2-all-20261219`、`runs/memory-recheck-20261219`、`runs/r3-review-20261219`、对应工具和原路径。使用 Node.js 24 和启用断言的 Python。首次准备会在 R3 目录生成独立桥接文件。复验时校验来源、版本与摘要，保留 R2 封存内容。

```powershell
python -B -X utf8 -m recheck.live prepare
python -B -X utf8 -m recheck.audit
python -B -X utf8 -m recheck.verify_live
python -B -X utf8 -m recheck.summary
```

- [历史复验](recheck/audit.py) 按原始词元顺序分别截取 256 和 1024 词元，再处理元数据。保留同一用户最近四轮。先核对完整候选集和 [ReMe 分片归属](recheck/notes.py)，再检查作答输入。结果表将必要事实值覆盖和完整原话覆盖分列。
- [实机回放](recheck/live.py) 依赖原实验插件安装、隔离存储和对应的模型服务。每个主体均使用新实例。例如 `python -B -X utf8 -m recheck.live neo4j xs01 --attempt local1` 会创建独立尝试，可能产生模型费用。[复验清单](recheck/verify_live.py) 固定读取 57 组原始 `a1` 运行。Mnemon 的 61 会话单次写入探针由 `python -B -X utf8 -m recheck.probe` 单独生成，已有目录会拒绝重跑。
- `direct` 表示按提问会话查询一次。`assisted` 仅用于 Fish、ROFM、Suzu，按当前会话及本人已出现的历史会话逐个检索、逐轮交错合并。补查会增加请求量，不计入直接检索结果。专用实例的隔离不能证明插件原生的共享租户隔离。
- [作答复验](recheck/reader.py) 默认只核验已有回执。批次 `archive` 使用一般时间提示，`clock` 保持同一用户输入并明确禁止复述记录时钟，`replay` 在实机样本使用相同的严格规则。仅显式追加 `--execute` 才会向原作答服务补发缺失的诊断请求。汇总不执行盲评，不能据此改写正式分数。

## 灵枢回放与修订题库 R2

这是公开题的工程复查。旧版 50 题和历史分数保持原样。R2 按 12 套回放共 241 条消息、65 道问题。按共享事实合并成 49 组，每组先求题位通过率，再等权平均。另 8 套 50 题只做机制对照。四条撤回后的追问不计入正向检索覆盖，单独核对撤回前的命中、指令回执、原始候选、作答输入和回答。无关记录应继续可读。拒答和空召回都不能单独证明删除。两名用户的各自票签和授权日程提供双向阳性对照。

以下命令只依赖 Python 标准库和同仓库的 `mem-bench`。导出到新目录，保留旧版到新版的 [映射生成规则](revised_bank/build.py)。校验会检查历史题包与 R2 的固定摘要、时间、证据、配对条件和对照划分。

```powershell
python -B -X utf8 -m revised_bank --output runs/r2-bank
python -B -X utf8 -m revised_bank --check runs/r2-bank
python -B -X utf8 -m unittest -v revised_bank.test_dataset revised_bank.test_replay lingshu.test_bridge
```

实机路径已在 Windows、Python 3.14、Node.js 24.24、DSH 0.3.0-rc.2、`@furongjun1999/dsh-memory` 0.12.0 测试。使用专用实验目录，如 `homes/pilot-lingshu/profiles/web`。仅安装基础包、ACP 应用和灵枢，插件及依赖保存在该配置的 `node_modules` 中。设置 `DSH_T3_NODE` 和 `DSH_T3_RUNTIME` 指向 Node 可执行文件和包含 DSH 的运行时根目录。每次启动创建新的数据目录，保留原始证据。切勿将个人聊天或线上配置用于这项测试。

```powershell
$env:LINGSHU_TEST_HOME = 'homes/pilot-lingshu'
python -B -X utf8 -m unittest -v lingshu.test_bridge
python -B -X utf8 paired_recheck.py --home $env:LINGSHU_TEST_HOME --output runs/r2-core
python -B -X utf8 paired_recheck.py --home $env:LINGSHU_TEST_HOME --arm paced --controls --output runs/r2-extra
```

- [回放器](paired_recheck.py) 默认分别运行每条间隔至少 8.5 秒的定速组和无额外等待的压力组。用 `--suite r2_06` 可单测撤回。定速用于检测限流影响，不能代表用户的实际发言分布。每套、每种节奏和每个主体独立存储，套内保持原会话边界。沿用插件默认写入规则，每五条调用一次维护。只投递原话和必要协议字段，检索请求只带主体、问题和预算。遇到写入错误、权限拒绝、健康或维护失败时中止。暂缓不补写，重复不计为新写入。
- [适配器](lingshu/adapter.py) 在独立进程中发出真实 DSH 消息事件。[宿主](lingshu/host.mjs) 观察原生写入回执并核对新节点。主库读取使用 `session`、`hot_first=false`、`k=8`，保留原顺序。主体分库和强制查主库均为适配器提供的条件。用 `mode="shared"` 或 `mode="private"` 可单独诊断同库分会话或私有写入。健康检查只报告运行态，私有写入能否成功需看实际回执。
- 原 Node 入口 `node dsh_mem_bridge.mjs --runtime 0.3.0-rc.2 --plugin lingshu --home homes/pilot-lingshu --port 19101` 会启动 [本机兼容桥](lingshu/bridge.py)。使用当前 Node 及 `DSH_T3_PYTHON` 指定的 Python，默认命令为 `python`。每个进程一次服务一个活动命名空间，先调用 `/reset`。重置换代并保留旧证据。旧参数 `--lingshu-reset-all` 无需再传。加 `--lingshu-private` 会请求真实私有写入，权限不足时返回失败。通用 HTTP 客户端会把 `ok=false` 当错误，需统计暂缓后继续回放时使用上面的专用回放器。
- JSONL 供本地审计，含运行信息、原始候选和裁切后证据。仅成功且通过来源检查的 `retrieve` 事件有 `reader` 字段，限本人截至提问时的最近四条原话、至多 256 个基准词元的检索正文和问题。遇到未知归属、越界、未来记录、错误或超预算时记录 `blocked`。不要转发整份日志。工具不调用在线模型，语义评分需另做独立盲评。联答须核对每个值所属的对象，冲突题须核对来源与未决状态。公开修订题与旧回归分别统计，均不用于正式排名。

灵枢兼容桥的健康检查和读写请求均需要 Bearer 令牌。启动消息的 `token_file` 字段给出令牌文件路径。可传入 `--port 0` 让系统分配端口，再把启动消息中的 `url` 和 `token_file` 分别传给 `smoke_client.mjs` 的地址参数和 `--token-file`。默认的动态端口令牌文件带随机标识，多个实例可以同时启动。

## 桥接与复核

- `bridge_pmem.py` 默认只追加用户轮次，按命名空间和主体分库，通过关键词搜索。设置 `PMEM_SRC` 指向独立安装的 [PMem](https://github.com/dnciyun/dsh-PMem) 的 `src` 目录，或在本地放入 `vendor/dsh-PMem/src`。实验版本为 0.41.0，提交 `8d2c81ec85299b3ef0e483b10b5d3e5b4999084b`，上游声明 PolyForm Noncommercial 1.0.0。仓库不分发上游代码。`--retract-demo` 仅供调试撤回接口。
- `dsh_mem_bridge.mjs` 面向已安装的 DSH 宿主和单个候选插件。使用 Node.js 24，设置 `DSH_T3_RUNTIME` 指向含有 `node_modules` 的对应版本运行时。`lab_paths.mjs` 校验版本。每个插件使用单独的 `homes/<名称>/profiles/web` 实验配置，需事先通过 DSH 安装候选插件。**重置可能清空整个插件存储**，请使用可丢弃的目录，避免链接到日常使用的配置。不要让两个进程共享实验目录。
- `smoke_client.mjs` 向指定的 DSH 回环桥写入两个虚构主体并打印查询、重置结果。需要桥支持 `GET /health`。`suzu_http_adapter.py` 可为慢插件配置 HTTP 超时。`memos_supervisor.mjs` 为 MemOS 提供进程级重置，依赖 `homes/pilot-memos01c` 和 DSH 0.1.7-rc.1。`shims/rofm-shim` 为 ROFM 提供固定的模拟令牌读数。
- MemSearch 依赖 `MEMSEARCH_EXE` 或 `tools/bin/memsearch`（Windows 带 `.exe`）。`tools/memsearch_isolated.py` 固定实验库和缓存。`local_embeddings_shim.mjs` 在本机 18901 端口提供 1024 维词面哈希向量。Neo4j、DREAM、Mnemon 等仍需各自的宿主环境和外部依赖。
- 在线模型路由为可选集成。`local_openai_proxy.mjs` 默认使用 `homes/openai-proxy`。它和桥的 `--live-llm`、Mnemon 写入路径依赖独立安装的 `dsh-t3-acp` 提供的 `src/providers.mjs`。可设置 `DSH_T3_ACP_ROOT` 指向安装目录，`DSH_LAB_WEB` 指向另行配置的实验 Web 配置目录。只在确有调用授权和预算时启动，代理无法证明上游的实际部署版本。

## 本地服务的鉴权与边界（ML-F01/ML-F02）

`local_openai_proxy.mjs`、`dsh_mem_bridge.mjs`、`memos_supervisor.mjs`、`bridge_pmem.py`（包括桥的 `/health`）的**所有端点**现在都要求 `Authorization: Bearer <token>`，并统一校验：

- **128-bit token**：未显式提供时在启动时生成 32 位十六进制 token，并写入仅当前用户可读的 token 文件（POSIX 0600；Windows 用 icacls 去掉继承 ACL）。默认文件分别为 `runs/openai-proxy-<port>.token`、`runs/bridge-<plugin>-<port>.token`、`runs/memos-supervisor-<port>.token`、`runs/pmem-bridge-<port>.token`。可用 `--token-file` 复用已有文件，或用环境变量显式指定：`MEM_LAB_PROXY_TOKEN`/`MEM_LAB_PROXY_TOKEN_FILE`、`MEM_LAB_BRIDGE_TOKEN`/`MEM_LAB_BRIDGE_TOKEN_FILE`、`MEM_LAB_SUPERVISOR_TOKEN`/`MEM_LAB_SUPERVISOR_TOKEN_FILE`、`MEM_LAB_PMEM_TOKEN`/`MEM_LAB_PMEM_TOKEN_FILE`。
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

[评审与校准手册](REVIEW.zh-CN.md)第 3 节介绍如何用 `experimental_calibration.py` 逐题保存裁判响应，断点续跑并离线复算。实验报告只用于诊断，正式校准和签名步骤见第 4 节。

先按 [blind_sampling.py](blind_sampling.py) 的 `SYSTEMS` 准备 10 个已复核的公开回放目录。默认在 `mem-lab/runs` 下查找，可通过 `DSH_MEM_LAB_RUNS` 指向外部运行目录。每个目录只能有一个 `candidate-*`，需包含 `run_1` 的检索记录。仓库不含真实批次。已有批次只需执行 `audit-blind`，不会请求模型。

新批次要先启动可用的本机作答端点，默认地址为 `http://127.0.0.1:18900`。**导出会产生真实模型调用**。每个系统贡献 5 条公开回放，打乱并重编号。作答输入只保留预算内完整命中的公开原句和近期窗口。评审依据是同一主体截至提问时的授权对话。处理后的回答仅用于校准准备。代理启动后会把 token 写入 `runs/openai-proxy-18900.token`（或 `--token-file`/`MEM_LAB_PROXY_TOKEN` 指定的位置）；`export-blind` 会自动读取该文件，也可显式传 `--token-file`。

```powershell
$runs = if ($env:DSH_MEM_LAB_RUNS) { $env:DSH_MEM_LAB_RUNS } else { 'runs' }
python -B -X utf8 prepare_formal_readiness.py export-blind --out-dir (Join-Path $runs 'formal-readiness') --token-file runs/openai-proxy-18900.token
python -B -X utf8 prepare_formal_readiness.py audit-blind
```

已完成批次禁止覆盖。中断后沿用原设置续跑，工具会复用已保存且通过核对的回执。评审页、打印表和私有清单都成功写入后，才会生成表示批次完成的 `blind_pack_unlabeled.json`。核验通过后只向两位评审分发 `formal-readiness/blind_review.html`。相邻的 `formal-readiness-private` 目录包含来源、种子、回执与 `review_queue`。`probe_blind_edge_cases.py` 单独调用在线模型生成 6 条受控诊断（`--token-file` 同上），禁止混入正式标注。后续步骤见[评审与校准手册](REVIEW.zh-CN.md)。

**盲标指纹与计费保护（ML-F04）**：`check_blind` 只硬拒绝真正的基础设施/来源标记（`FUTURE_CANARY`、`bridge-sessions`、`memos_*`、`mem-*-*`、`pilot-memsearch`、`source_kind` 等）。URL（`https://...`）、`DeepSeek`、`dream`/`fish`/`keeper`/`memos` 等普通英文词以及 Windows 盘符路径不再误伤；自由文本中的歧义命中只记入私有清单的 `review_queue`（`status/reviewer/conclusion` 字段供人工复核记录），不会中断导出。所有请求在**第一次付费调用之前**先整体预检（硬标记失败时不调用模型、不写回执）；模型返回后立即保存已付费回执，若回答仍触发硬标记则连同 `quarantine` 一起保存并中止，续跑会直接报隔离错误而不会重复计费。
