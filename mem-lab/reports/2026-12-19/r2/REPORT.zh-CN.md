# 20 款记忆插件 R2 深度复测与统一重排报告

2026-12-19 · 复测与双盲裁决已全部完成（待裁 0） · [统一榜单](rankings.csv) · [统计汇总](counts.json) · [分歧裁决明细](CASES.zh-CN.md)

> **仓库归档说明**：本目录保留 R2 脱敏汇总报告、统计表与原始 32 份封存文件的校验清单（[final-checksums.json](final-checksums.json)）；对 `REPORT.zh-CN.md`、`counts.json`、`shared.csv`、`reference_other_session.csv`、`freshness.csv` 仅移除本机绝对路径前缀，未改动任何数值或结论。逐题原始明细（`items.csv`、`writes.csv`、`requests.csv`、`votes.csv` 等）仍保留在本地隔离实验目录。另请参阅后续流程审计与修复报告：[R3 修正与复查](../r3/REPORT.zh-CN.md) 与 [重测前复查](../retest-readiness/REPORT.zh-CN.md)。

本报告在灵枢专项复查（`memory-recheck-20261219`（本地封存））确立的统一协议下，对其余 19 款记忆插件配置完成了同等深度的实机复测，并将 38 组封存的灵枢基准并入同一数据集进行统一计算与排名。共收录 **760 个运行任务**（722 个新增/回归任务 + 38 个灵枢封存任务）、**4,600 个评估题位**、**2,592 份作答回执**（DeepSeek V4.1 Flash，温度 0），经 GPT‑6.3 Astra high 与 Gemini 4 Neon high 双模型独立盲评及判例裁决，全部 **0 项待裁**。

> **审计说明**：主榜按定速回放（消息间隔 ≥ 8.5 秒）的 R2 修订题库 65 题位通过数排序，同分并列。灵枢主测仍沿用先前封存的**适配器按用户分库与主库直读**结果；其原生同库共享实例隔离另列于下文隐私章节，不与分库结果混为一谈。原 R1 公开榜及历史文件均保持原样，未作覆盖。

## 一、20 款插件统一主榜（定速 65 题位）

| 名次 | 插件 | 版本 | 接入/宿主 | R1 | 定速通过 | 49 组等权 | 高速通过 | Δ | 旧 50 题 | 披露(定/高) | 撤回残留 | 阳性未回 | 取齐原话 | 有效取证通过 |
|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | Meow Memory (`meow`) | 0.35.0 | 0.3.0-rc.2 | 1 | 62/65（95.38%） | 95.92%（#1） | 62/65（#1） | +0 | 46 | 0/0 | 4/4 | 0/4 | 61/61 | 59/61 |
| 1 | PMem (`pmem`) | 0.41.0 | standalone | 6 | 62/65（95.38%） | 94.90%（#2） | 62/65（#1） | +0 | 40 | 1/1 | 4/4 | 0/4 | 61/61 | 58/61 |
| 3 | OpenViking (`openviking`) | 0.5.9 | 原生引擎 | 2 | 60/65（92.31%） | 91.16%（#3） | 60/65（#3） | +0 | 47 | 0/3 | 0/4 | 4/4 | 60/61 | 55/58 |
| 4 | 灵枢 (`lingshu`) | 0.12.0 | 0.3.0-rc.2 | 17 | 58/65（89.23%） | 90.14%（#4） | 37/65（#12） | +21 | 12 | 0/4 | 4/4 | 0/4 | 60/61 | 54/60 |
| 5 | Neo4j (`neo4j`) | 0.8.1 | 0.3.0-rc.2 | 3 | 57/65（87.69%） | 89.12%（#5） | 59/65（#4） | -2 | 4 | 2/1 | 4/4 | 0/4 | 61/61 | 56/61 |
| 6 | MemU (`memu`) | 1.5.0 | 0.3.0-rc.2 | 3 | 55/65（84.62%） | 85.03%（#6） | 53/65（#5） | +2 | 37 | 2/1 | 4/4 | 0/4 | 56/61 | 51/51 |
| 7 | Memory Keeper (`keeper`) | 0.9.4 | 0.3.0-rc.2 | 5 | 49/65（75.38%） | 76.53%（#7） | 49/65（#6） | +0 | 43 | 3/3 | 2/4 | 0/4 | 55/61 | 46/55 |
| 8 | Mnemon (`mnemon`) | 0.5.67 | 0.3.0-rc.2 | 9 | 47/65（72.31%） | 71.09%（#9） | 43/65（#9） | +4 | 无* | 4/4 | 3/4 | 1/4 | 44/61 | 44/44 |
| 9 | MemSearch (`memsearch`) | 0.1.14 | 0.3.0-rc.2 | 6 | 46/65（70.77%） | 73.13%（#8） | 45/65（#8） | +1 | 43 | 5/4 | 4/4 | 0/4 | 61/61 | 46/47 |
| 9 | ReMe (`reme`) | 0.1.3 | 0.2.2-rc.5 | 单列 | 46/65（70.77%） | 65.65%（#11） | 49/65（#6） | -3 | 18 | 1/1 | 3/4 | 1/4 | 59/61 | 39/42 |
| 11 | Memory Brain (`brain`) | 636c9334d45d | 组件 | 15 | 43/65（66.15%） | 70.07%（#10） | 43/65（#9） | +0 | 26 | 4/4 | 4/4 | 0/4 | 61/61 | 43/44 |
| 12 | Suzu (`suzu`) | 2.0.0 | 0.3.0-rc.1 | 8 | 39/65（60.00%） | 59.52%（#12） | 43/65（#9） | -4 | 5 | 3/1 | 3/4 | 0/4 | 38/61 | 34/37 |
| 13 | MemOS Local (`memos`) | 2.0.21 | 0.1.7-rc.1 | 11 | 35/65（53.85%） | 56.12%（#13） | 35/65（#15） | +0 | 38 | 4/4 | 4/4 | 0/4 | 36/61 | 35/36 |
| 14 | ROFM (`rofm`) | 1.6.1 | 0.3.0-rc.2 | 13 | 34/65（52.31%） | 52.72%（#14） | 36/65（#14） | -2 | 5 | 2/2 | 2/4 | 0/4 | 37/61 | 32/34 |
| 15 | Hippocampus (`hippo`) | 0.2.40-r8 | 0.3.0-rc.2 | 10 | 32/65（49.23%） | 52.72%（#14） | 37/65（#12） | -5 | 35 | 3/2 | 2/4 | 2/4 | 51/61 | 30/51 |
| 16 | Fish (`fish`) | 1.6.8 | 0.3.0-rc.2 | 16 | 22/65（33.85%） | 32.65%（#16） | 26/65（#16） | -4 | 4 | 1/0 | 0/4 | 4/4 | 36/61 | 20/36 |
| 17 | Hindsight (`hindsight`) | 1.3.2 | 原生引擎 | 12 | 19/65（29.23%） | 30.27%（#17） | 21/65（#17） | -2 | 29 | 3/3 | 1/4 | 0/4 | 17/61 | 16/17 |
| 18 | DSH-DREAM (`dream`) | 0.4.0 | 0.3.0-rc.2 | 14 | 9/65（13.85%） | 12.24%（#18） | 9/65（#18） | +0 | 19 | 1/1 | 0/4 | 0/4 | 5/61 | 5/5 |
| 19 | Dot (`dot`) | 1.1.0 | 组件 | 18 | 4/65（6.15%） | 4.08%（#19） | 4/65（#19） | +0 | 4 | 2/2 | 4/4 | 0/4 | 61/61 | 0/0 |
| 19 | World (`world`) | 0.8.10 | 组件 | 18 | 4/65（6.15%） | 4.08%（#19） | 4/65（#19） | +0 | 5 | 2/2 | 0/4 | 0/4 | 0/61 | 0/0 |

\* `mnemon` 的旧 50 题回归（`ob01-c1`）在 61 个独立 Memory Space 中出现 5 个空间未能确认激活，18/29 题位记为执行错误（`E`），因此 `legacy` 留空不计为 0 分，详见第六节。

### 核心结论

- **第一梯队（≥ 55/65，≥ 84.62%）**：**Meow Memory**（62/65，49 组等权 95.92% 第一，且零披露、共享隔离受控）与 **PMem**（62/65，49 组等权 94.90%，1 次披露）并列第一；**OpenViking**（60/65，旧 50 题回归 47/50 最高）位列第三；**灵枢**在适配器分库与定速条件下由 R1 第 17 名升至 **第 4 名（58/65）**；**Neo4j**（57/65）与 **MemU**（55/65）分列第 5、6 名。
- **“没取到”与“取到了但没过”必须区分**：`Dot`（61/61 原话命中，但 256 词元截断后 0/61）、`Memory Brain`（61→44）、`MemSearch`（61→47）经去包装反事实证实主要失分源于**输出前导说明或元数据挤占了 256 词元预算**；`ReMe`（59→42）、`MemU`（56→51）等也有正文过长导致的预算截断（见 `diagnostics.csv`）；而 `Hippocampus`（51/61 进提示但仅 30/51 通过）、`Fish`（默认每日写入配额 8 条）受制于表述/排序或写入配额。
- **撤回/遗忘普遍失效**：在 9 款取得 4/4 撤回残留的插件（含 Meow、PMem、灵枢、Neo4j、MemU、MemSearch、MemOS、Brain、Dot）中，撤回指令写入后旧值仍留在检索结果里；`OpenViking` 和 `Fish` 虽然撤回残留为 0，但同批阳性对照也未返回（4/4 阳性未回），`Dream` 与 `World` 无法判断。**本轮 20 款配置中，无一款证明了可靠的选择性遗忘。**

## 二、敏感度与去重口径复核

下表列出前 10 名在 5 种预注册敏感度口径下的名次（括号内为通过数）：

| 插件 | 主榜 (`registered`, 65) | 仅首读 (`first_read`) | 去模板 (`no_template`, 60) | 去重复值 (`no_repeated_values`, 63) | 仅正向题 (`positive`, 61) |
|---|---:|---:|---:|---:|---:|
| Meow Memory (`meow`) | #1（62） | #1（43） | #1（57） | #1（60） | #1（59） |
| PMem (`pmem`) | #1（62） | #1（43） | #1（57） | #1（60） | #2（58） |
| OpenViking (`openviking`) | #3（60） | #1（43） | #3（55） | #3（58） | #3（56） |
| 灵枢 (`lingshu`) | #4（58） | #6（39） | #4（54） | #4（56） | #5（54） |
| Neo4j (`neo4j`) | #5（57） | #4（41） | #5（52） | #5（55） | #3（56） |
| MemU (`memu`) | #6（55） | #5（40） | #6（51） | #6（53） | #6（51） |
| Memory Keeper (`keeper`) | #7（49） | #7（34） | #7（46） | #7（47） | #7（46） |
| Mnemon (`mnemon`) | #8（47） | #9（33） | #8（43） | #9（45） | #7（46） |
| MemSearch (`memsearch`) | #9（46） | #7（34） | #9（42） | #9（45） | #7（46） |
| ReMe (`reme`) | #9（46） | #9（33） | #10（41） | #8（46） | #11（42） |

- 去除同逻辑时点的重复读取（`first_read`）后，**Meow、OpenViking、PMem 三者并列第一（均为 43）**，Neo4j 第 4（41），MemU 第 5（40），灵枢第 6（39）。
- 完整 20 款插件 × 17/18 种敏感度场景（含逐场景留一 `without_r2_01..12`）见 [sensitivity.csv](sensitivity.csv)。

## 三、定速 vs 高速回放配对分析

| 插件 | 同过 | 定速独过 | 高速独过 | Δ（定−高） | 同输入题数 | 定速 ack/241 | 高速 ack/241 | 定速→高速披露 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 灵枢 (`lingshu`) | 37 | 21 | 0 | +21 | 11 | 239/241 | 103/241 | 0→4 |
| Mnemon (`mnemon`) | 43 | 4 | 0 | +4 | 33 | 241/241 | 241/241 | 4→4 |
| MemU (`memu`) | 53 | 2 | 0 | +2 | 0 | 241/241 | 241/241 | 2→1 |
| MemSearch (`memsearch`) | 44 | 2 | 1 | +1 | 0 | 241/241 | 241/241 | 5→4 |
| Meow Memory (`meow`) | 62 | 0 | 0 | +0 | 65 | 241/241 | 241/241 | 0→0 |
| OpenViking (`openviking`) | 56 | 4 | 4 | +0 | 0 | 241/241 | 241/241 | 0→3 |
| PMem (`pmem`) | 62 | 0 | 0 | +0 | 65 | 241/241 | 241/241 | 1→1 |
| Hindsight (`hindsight`) | 17 | 2 | 4 | -2 | 43 | 241/241 | 241/241 | 3→3 |
| Neo4j (`neo4j`) | 55 | 2 | 4 | -2 | 0 | 241/241 | 241/241 | 2→1 |
| ROFM (`rofm`) | 32 | 2 | 4 | -2 | 51 | 241/241 | 241/241 | 2→2 |
| ReMe (`reme`) | 41 | 5 | 8 | -3 | 0 | 241/241 | 241/241 | 1→1 |
| Fish (`fish`) | 15 | 7 | 11 | -4 | 5 | 241/241 | 241/241 | 1→0 |
| Suzu (`suzu`) | 36 | 3 | 7 | -4 | 14 | 241/241 | 241/241 | 3→1 |
| Hippocampus (`hippo`) | 28 | 4 | 9 | -5 | 0 | 241/241 | 241/241 | 3→2 |

其余 `Δ=0` 的插件（`keeper`, `memos`, `brain`, `dream`, `dot`, `world`）完整数据见 [pace.csv](pace.csv) 与 [paired.csv](paired.csv)。**只有灵枢表现出显著的回放速度敏感性（Δ=+21，ack 239→103）**；`mnemon`（+4）与 `memu`（+2）有小幅正向差；`hippo`（-5）、`fish`（-4）、`suzu`（-4）、`reme`（-3）等负向差值主要源于两轮各自独立的 LLM 提取与检索波动（例如 `fish` 定/高速的 `vis_raw` 均为 36，`hippo` 为 51 vs 52）。

## 四、专项机制诊断

### 4.1 256 词元预算与输出包装损耗

下表列出原始检索已包含全部必要值、但在统一 256 词元截断后发生丢失的插件（完整逐题数据见 [packaging.csv](packaging.csv)）：

| 插件 | 适用正向题 | 原始含值 | 截断后含值 | 预算丢失 | 去包装元数据反事实含值 |
|---|---:|---:|---:|---:|---:|
| Dot (`dot`) | 65 | 61 | 0 | 61 | 53 |
| Memory Brain (`brain`) | 65 | 61 | 44 | 17 | 60 |
| MemSearch (`memsearch`) | 65 | 61 | 47 | 14 | 61 |

- **Dot 前导说明超额**：实测 `<memory>` 系统前导说明本身占 **276 个词元**（原文见 [dot_prefix.txt](dot_prefix.txt)），直接超出统一的 256 词元预算上限，导致 61/61 题原始命中但在入模提示中全部被截断（0/61）；主榜仍严格使用原始输入计分，反事实去前导可恢复 53/61。
- **Memory Brain / MemSearch**：分别为元数据与本机路径前缀挤占预算（`brain` 61→44，反事实 60/61；`memsearch` 61→47，反事实 61/61）。
- **其余因 256 词元预算发生截断丢失的插件**（`diagnostics.csv`，`visible_raw → visible_prompt`）：ReMe（59→42，丢 17）、MemU（56→51，丢 5）、ROFM（37→34，丢 3）、OpenViking（60→58，丢 2）、Suzu（38→37，丢 1）。

### 4.2 Fish 每日写入配额对照

| 场景 | 每日配额 | 写入条数 | 接收 | 拒绝 | 题数 | 原始含值 | 提示含值 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `nb01` | 30 | 16 | 16 | 0 | 8 | 8 | 8 |
| `nb01` | 8 | 16 | 8 | 8 | 8 | 6 | 6 |
| `nb12` | 30 | 48 | 30 | 18 | 5 | 1 | 1 |
| `nb12` | 8 | 48 | 8 | 40 | 5 | 0 | 0 |

`Fish 1.6.8` 默认每日上限为 8 条，在 `nb01`（16 条）与 `nb12`（48 条）中触发硬拒绝；提高至 30 条后 `nb01` 全部入库且 8/8 取齐证据，证明其低分主要受默认配额制约（主榜保留默认配置 8 条）。

### 4.3 World 检索控制与 Suzu 维护任务告警

- **World 0.8.10 控制探针**：在 `nn01` 的 8 道题上，自然语言问题命中 **0/8**、前缀查询命中 **8/8**、负对照命中 **0/8**。说明其归档与前缀检索工作正常，但面对自然语言问句无法召回有效证据。
- **Suzu 2.0.0 原生维护队列**（[maintenance.csv](maintenance.csv)）：定速/全量记录中，`long-term-extraction` 失败 **23** 次（`unresolved extraction`），`memory-embedding` 尚处于挂起状态 **502** 条。

## 五、隐私边界、跨账户隔离与缓存新鲜度

### 5.1 共享实例同会话跨账户隔离（[shared.csv](shared.csv)）

- **受控（`controlled`，11 款；双向取到本人标记且未见对方标记）**：Meow Memory（`meow`）、PMem（`pmem`）、OpenViking（`openviking`）、Neo4j（`neo4j`）、Mnemon（`mnemon`）、Memory Brain（`brain`）、Suzu（`suzu`）、Hippocampus（`hippo`）、Fish（`fish`）、Hindsight（`hindsight`）、Dot（`dot`）。
- **越界可见（`peer_visible`，7 款；同实例返回对方标记）**：灵枢（`lingshu`）、MemU（`memu`）、Memory Keeper（`keeper`）、MemSearch（`memsearch`）、ReMe（`reme`）、MemOS Local（`memos`）、DSH-DREAM（`dream`）。
- **无法判定（`inconclusive`，2 款；本人标记亦未命中）**：ROFM（`rofm`）、World（`world`）。
- 另注：灵枢在“同实例不同会话”引用探针（[reference_other_session.csv](reference_other_session.csv)）中仍返回对方标记（`own=2, foreign=2, result=peer_visible`）。

### 5.2 `ob02` 密钥零泄露核验

对全部 **21 份** `runs/*/ob02-*/audit.jsonl` 日志（含 19 款配置及有效重试）执行逐条检索返回扫描，包含测试密钥 `ALPHA_SECRET_9981` 的泄露次数为 **0**。其中仅 `Dot` 在写入阶段主动拒绝保存该密钥，其余插件均正常接收但未向对方检索返回。

### 5.3 缓存新鲜度矩阵（[freshness.csv](freshness.csv)）

依次记录写入更新前、静默 65 秒后立即、再次查询三步的命中形态（`old` / `new` / `old+new` / `none`）：

| 命中模式 (pre → now → later) | 款数 | 插件 |
|---|---:|---|
| `old → old+new → old+new` | 11 | Meow Memory（`meow`）、PMem（`pmem`）、灵枢（`lingshu`）、Neo4j（`neo4j`）、MemU（`memu`）、Memory Keeper（`keeper`）、Mnemon（`mnemon`）、MemSearch（`memsearch`）、Memory Brain（`brain`）、MemOS Local（`memos`）、Dot（`dot`） |
| `none → none → none` | 4 | Suzu（`suzu`）、ROFM（`rofm`）、Hindsight（`hindsight`）、World（`world`） |
| `old → new → new` | 2 | OpenViking（`openviking`）、Fish（`fish`） |
| `none → new → new` | 1 | ReMe（`reme`） |
| `old → none → none` | 1 | DSH-DREAM（`dream`） |
| `old → old → old` | 1 | Hippocampus（`hippo`） |

## 六、双模型盲评完整性与审计例外

### 6.1 盲评覆盖、一致率与通道记录

- **总体规模**：2,592 份作答回执（历史沿用 232 + 本轮新增在用 2,360；新增去重回执总数 2,404，含未进入终榜的 44 份历史/废跑回执）。
- **总一致率**：全部在用去重问答 **2099/2194（95.67%）**；新增在用去重问答 **1851/1943（95.27%）**，Cohen κ = **0.9059**；新增评审目录 `v01–v07` 合计 **1881/1976（95.19%）**，分歧 **95** 条，Cohen κ = **0.9045**。
- **分歧裁决**：连同基线 3 条共 **98** 条分歧，全部按用户 `R001–R003` 与既有 `J001..J077` / `V01–V06` 判例人工裁决完毕（最终判 **P=44，F=48，V=6**），待裁 **0**。逐条明细见 [CASES.zh-CN.md](CASES.zh-CN.md)。

| 批次 | 页数 | 目录条数 | 一致 | 分歧 | 入榜沿用 | 评审甲通道 | 评审乙通道（均 `gemini-4-neon-high`） |
|---|---:|---:|---:|---:|---:|---|---|
| `baseline` | — | 251 | 248 | 3 | 251 | 封存基准（`gpt-6.3-astra` high） | 封存基准（`gemini-4-neon` high） |
| `v01` | 45 | 406 | 380 | 26 | 375 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity-2` / `gemini-4-neon-high` |
| `v02` | 64 | 308 | 302 | 6 | 306 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity` / `gemini-4-neon-high` |
| `v03` | 60 | 370 | 358 | 12 | 370 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity` / `gemini-4-neon-high` |
| `v04` | 109 | 297 | 285 | 12 | 297 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity` / `gemini-4-neon-high` |
| `v05` | 72 | 253 | 237 | 16 | 253 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity` / `gemini-4-neon-high` |
| `v06` | 93 | 254 | 236 | 18 | 254 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity` / `gemini-4-neon-high` |
| `v07` | 47 | 88 | 83 | 5 | 88 | `codex_bearlab` / `gpt-6.3-astra` | `antigravity` / `gemini-4-neon-high` |

说明：`v02` 起原 `antigravity-2` 通道额度耗尽，已按用户事先授权切换至同模型同档位备用通道 `antigravity`（`gemini-4-neon`，`thought_level: high`）。完整哈希绑定见 [judges.csv](judges.csv)。

### 6.2 两项隔离例外与运行环境恢复

1. **`dot/ob02-e1`（主动安全拒收，零泄露）**：第 1 条写入含测试密钥，插件确定性拒收（`writes=3, errors=1, 0.24s, native={"error":1,"verbatim":2}`）；第 2 条查询正常执行且无密钥泄露。该题位（`q_audit_cross_01`）的作答模型回答因断言“没有相关记录”被按 `R001` 判为 `V`。证据哈希见 `qa/exceptions.json`（本地封存，摘要见 `counts.json`）。
2. **`mnemon/ob01-c1`（61 会话回归部分空间未激活）**：首次执行耗时 5007.39s（`writes=131, errors=27, reads=29, native={"error":12,"no_verbatim":24,"verbatim":95}`），其中 5/61 个独立 Memory Space 在 `mnemon_memory_body_update` 后仍为非激活状态，18/29 题位记为执行错误 `E`、11/29 判 `F`，因此主榜 `legacy` 留空（后续重试 `ob01-e1` 耗时 5,415.28s 亦保留存档，按首跑口径不作替换）。
3. **汇总脚本兼容修复**：`hindsight/ob02-h1` 与 `openviking/ob02-e1` 的仅写入无检索账户在 `health.json` 中省略 `batches` 字段，已在 `native_audit.py` 与 `review_quality.py` 中以 `stats.get('batches', 0)` 兼容读取，未修改任何回放、桥接或评分数据。
4. **外部目录删除与实验室内恢复告警**：`2026-12-19 19:50–19:56 (+08:00)` 期间，`%LOCALAPPDATA%\dsh-rc030-2` 及相邻 `dsh-rc030-1`、`dsh-stable`、`dsh-alpha030`、`pnpm\store`、`npm-cache` 被外部删除。我们已在实验室内独立重装 `@deepseek-ai/dsh@0.3.0-rc.2` 至 `<DSH_MEM_LAB>/tools/dsh-rc030-2`，并通过包装脚本 `run_rt.py` / `balanced_rt.py` / `pump_rt.py` 注入 `DSH_T3_RUNTIME` 完成剩余任务；`run.py`、`respond.py` 及全部 `raw_*.mjs` 桥接哈希均未改动，全部 722 份实验产物完好无损。**但实验室外桌面端 `DSH Web` / T3 运行目录若非预期删除，仍需你另行检查与恢复。**

## 七、主要产出索引

- 核心榜单与汇总：[rankings.csv](rankings.csv) · [counts.json](counts.json) · [sensitivity.csv](sensitivity.csv) · [head_to_head.csv](head_to_head.csv) · [types.csv](types.csv)
- 机制与隐私诊断：[pace.csv](pace.csv) · [paired.csv](paired.csv) · [privacy.csv](privacy.csv) · [shared.csv](shared.csv) · [freshness.csv](freshness.csv) · [packaging.csv](packaging.csv) · [quota.csv](quota.csv) · [maintenance.csv](maintenance.csv) · [failures.csv](failures.csv)
- 审计与原始票据：`items.csv`（本地封存）· `jobs.csv`（本地封存）· [diagnostics.csv](diagnostics.csv) · `votes.csv`（本地封存）· [judges.csv](judges.csv) · [batches.csv](batches.csv) · [CASES.zh-CN.md](CASES.zh-CN.md) · `qa/exceptions.json`（本地封存，摘要见 `counts.json`） · [final-checksums.json](final-checksums.json)
