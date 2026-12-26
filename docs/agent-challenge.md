# 多阶段交付与异常恢复

## 为什么增加第二批

2026 年 12 月 26 日的本地单配置诊断使用 DSH ACP、Cherry 返回的 DeepSeek V4.1 Flash 1214 标识、Standard 预设和 high 推理档位。[上一批](agent-hard.md) 12 道新题首遍全部通过，5 道复测中有 4 道通过。唯一失分是整数序号被写成了字符串。首遍 8 个数据脚本固定后，在 20 组新种子上离线回放通过 155/160 组，5 次失败均与漏掉没有有效读数的批次有关。回放只检验既有程序，不增加模型答卷数。

这次增加跨版本兼容、全局取舍、约束之间的相互影响和跨文件核对。明确指定整数、字符串、空批次和零值的写法。**第二批的实际通过率尚未测定。** 上述结果不用于推算新题得分。

## 固定题单

| 题单 | 内容 | 预跑两遍时累计答卷数 |
|---|---|---:|
| [agent-v3-pilot](../suites/agent-v3-pilot.json) | 每个维度两题，全部来自第二批 | 16 |
| [agent-v3](../suites/agent-v3.json) | 第二批的 18 道新题 | 36 |
| [agent-challenge](../suites/agent-challenge.json) | 18 道新题、9 道第一批题和 5 道插件压测 | 64 |

三套题单依次包含前一套。最后一套由 32 道自建题组成，按当前规则为 32 个簇。在合并历史结果时，parcels、instrument、charter 分别沿用 stock、lab、policy 的簇名。固定的 32 题不同时收入这三对新旧题。编程、办公、知识、长任务注意力分别有 11、11、4、6 题。维度等权分与按题配对的统计量用途不同。达到正式题数下限不代表足以检出小幅退化。

## 任务和验收

每题限时 1800 秒。星号列为固定预跑入选情况。

| 维度 | 任务 | 主要验收条件 | 预跑 |
|---|---|---|:---:|
| 编程 | outbox 结算消息 | 旧版状态迁移、整笔回滚、重复业务键、顺序确认和断点恢复 | ★ |
| 编程 | splice 三方合并 | 重复行唯一对齐、边界插入、传递冲突与原文保留 | ★ |
| 编程 | rollout 滚动升级 | 原子批次、禁配版本、冷却期和多目标最优 | |
| 编程 | yard 车辆调度 | 时间窗、固定终点、禁对穿与全局最优轨迹 | |
| 编程 | grid 表达式引擎 | 惰性分支、错误传播、跨轮重算、共享依赖 | |
| 编程 | timeline 历史配置 | 条件写入、整笔撤销、区间覆盖和历史来源 | |
| 办公 | rebates 月结调整 | 跨工作簿修订、季内阶梯、封顶与补差 | ★ |
| 办公 | clearing 双向取整 | 行列总额同时守恒、峰值与加权偏差、稳定裁决 | ★ |
| 办公 | roster 排班复核 | 跨日重叠、休息合并、日周双限与分队记账 | |
| 办公 | bundles 组合采购 | 精确覆盖、互斥报价、供应商费用与返还 | |
| 知识 | instrument 量具复核 | 按当时可见证书修正读数、空批次和舍入边界 | ★ |
| 知识 | grammar 档案释读 | 歧义解析、共同最优树计数、最小证据序列 | ★ |
| 知识 | charter 借阅细则 | 修订与勘误的两个生效时间、规则变化和依据 | |
| 知识 | catalog 版本校勘 | 多截面冲突排查、带方向的页码证据链 | |
| 长任务 | parcels 库存追溯 | 日志冲正、拆批搬运、两次快照与去向追踪 | ★ |
| 长任务 | repair 部件恢复 | 状态去重、共享依赖、互斥资源与全部最优解交集 | ★ |
| 长任务 | branches 版本重建 | 双亲共同基点、逐键裁决、无效后继传播 | |
| 长任务 | transit 班次换乘 | 历史公告、换线时间、连续乘车优惠与完整路径 | |

工程题使用原有 `repo_python` 判分器运行隐藏验收。两道工作簿题按 `ssb_cells` 核对指定区域的保存值，不校验样式或公式实现。其余 10 道使用 `self_json_strict` 核对对象、列表顺序及数值类型。细分得分仅供定位，需完整通过才记为成功。知识题测给定资料的应用能力。

## 预跑和复测

升级后题库摘要改变，请使用独立副本，按[运行流程](calibration-workflow.md)完成配置、setup、路由核对和冒烟。保留旧记录用于历史对照。不要合并不同题目指纹的答卷。

下面的命令只列出套件和计划。运行计划需要已有有效的 setup 记录。

```text
python bench/bench.py suites
python bench/bench.py pre --suite agent-v3-pilot --plan
```

接下来的三组命令会实际使用模型。每组先看计划和上一组的报告，确认预算后单独运行。按默认两遍、同一实验且前一组已完成计算，三次分别新增 16、20、28 份。中断恢复或配置变化时以实际计划为准。`--max-new` 只限制新增答卷数。

```text
python bench/bench.py pre --suite agent-v3-pilot --max-new 16
python bench/bench.py pilot-report --suite agent-v3-pilot
```

```text
python bench/bench.py pre --suite agent-v3 --plan
python bench/bench.py pre --suite agent-v3 --max-new 20
python bench/bench.py pilot-report --suite agent-v3
```

```text
python bench/bench.py pre --suite agent-challenge --plan
python bench/bench.py pre --suite agent-challenge --max-new 28
python bench/bench.py pilot-report --suite agent-challenge
```

前两套用于难度诊断。将运行故障、交付格式和实质错误分开核查。正式比较使用 `stage1 --suite agent-challenge` 的独立计划，默认双臂各五遍共 320 份，预跑不混入正式成绩。原 ACP 诊断未导入 CLI 账本。

## 生成同规则新输入

以下命令不调用模型。用新的空路径生成 12 道文件题的外部套件，包含工作簿、数据分片和独立的答案包。生成需要安装仓库依赖。2601 是本次随包种子，复测应另选未公开的种子。不同种子沿用同一簇，不能用来扩大独立题数。

```text
python tools/gen_challenge_data.py --seed 7328 --out ../rotation-v3-7328
python bench/selftest.py ../rotation-v3-7328
python bench/bench.py --suite-dir ../rotation-v3-7328 suites
```

参照[外部套件说明](../README.md#外部套件使用独立副本)运行。公开生成器与答案包不应对被测进程可读，保密评测需在独立环境中隔离。维护随包题库时，`manifest --add-workspaces` 只登记新增目录，对已登记任务保留原始哈希。
