# 四题挑战 `agent-v7`

从 1.5.0 起，完整包和[分机包](split-release.md)都可直接选跑这四道题。每个维度一个任务簇，和 Mini、Focus 无重题。适合观察模型如何处理多步约束、修订和交付，也可用于记录工具用量和耗时。

| 题号 | 要交什么 | 验收重点 |
|---|---|---|
| `code-repo-switchboard-24` | 修复账单网关并提供可执行的诊断样本 | 共 19 项检查，含 17 项回放行为检查和 2 项诊断检查。在至多 24 个事件内，让 10 种单一故障各自在不同的行首次显现。 |
| `pipe-batch-close-7101` | 分两轮结算三店的退款、撤回与分摊 | 逐项核对回执金额、部门补记和修订变化清单。 |
| `know-case-clearance-7101` | 分两轮判定两馆的使用授权 | 每轮核对 240 项行动的结论和各方函号，再检查纠正件引起的决定变化。 |
| `long-evidence-ring-7300` | 实现可重复调用的跨站对账函数 | 13 项检查共调用 14 次，含 13 组不同输入，覆盖 1 至 16 站。核对两版最优修复、并列方案统计和首次换派位置。 |

每题每遍限时 1,800 秒，整题全部满足才通过。关账和授权两题在首次作答后封存 `draft.json`，再在同一目录开启新会话交 `result.json`，共用时限。跑题器把两轮汇入一份 `delivery.json`。跨站对账题在一次调用中接收两版数据。

两种评分方式都只使用题面指定的源码。缓存题须保留 `gateway/__init__.py`、`gateway/service.py` 和 `gateway/views.py`，对账题只收 `reconcile.py`。缺少任一指定文件，整题未通过。额外的验证脚本不会进入判分目录。

## 选跑与复核

按[测试机说明](split-test.md)或[完整包校准流程](calibration-workflow.md)完成配置和 `setup`。先看计划。每遍 4 份答卷，通常启动 6 次 DSH。若将 `pre_repeats` 设为 3，新账本应有 12 份答卷和 18 个会话。

```sh
python bench/bench.py pre --suite agent-v7 --plan
```

下面按单遍示例运行。精简包默认单遍，完整包示例配置默认两遍，若需单遍请在 `setup` 前将 `pre_repeats` 设为 1。去掉 `--plan` 会调用模型并可能收费。`--max-new` 只限制新增答卷数。

```sh
python bench/bench.py pre --suite agent-v7 --max-new 4
```

分机测试包用 `python bench/exchange.py export --suite agent-v7 --out ../v7.zip` 交卷。完整包评分后可用 `python bench/bench.py pilot-report --suite agent-v7` 复核。两套流程均请单独报告本题单的结果。

完整包支持离线复核和两道文件题的材料轮换。

```sh
python -m pytest -q tests/test_v7.py tests/test_split_release.py
python bench/selftest.py tasks code-repo-switchboard-24 pipe-batch-close-7101 know-case-clearance-7101 long-evidence-ring-7300
python tools/gen_v7_data.py --seed 7102 --out ../rotation-v7-7102
python bench/selftest.py ../rotation-v7-7102
```

生成器输出关账、授权两题及独立答案包，输出目录须事先不存在。种子 7101 复现随包材料。更换种子会改变结算数据，授权题仅调整编号和行序。两个 Python 工程保持固定。轮换或重测同一任务簇不增加独立题数。

## 1214 预试记录

2026-12-31 在 Windows 上通过 OpenCode Go 的 DeepSeek V4.1 Flash 1214 普通路由，使用 DSH 0.4.1-alpha.1、Standard、high 和 3 个并发槽。独立 ACP 脚本按版本各收集 3 遍，每批结束后统一判分。下表的秒数为单题三遍中位数。

| 轮次 | 缓存 | 跨站队列 | 关账 | 授权 | 批次通过 |
|---|---:|---:|---:|---:|---:|
| 第一轮，原始四题 | 138.6 | 127.4 | 280.3 | 641.3 | 12/12 |
| 第二轮，28 步诊断与固定对账实例 | 381.4 | 326.5 | — | — | 6/6 |
| 第三轮，24 步诊断与通用对账函数 | 567.3 | 379.5 | — | — | 6/6 |

本版采用第一轮的关账和授权，以及第三轮的两个工程题。入包时明确了两轮共享时限、回执截止范围、两封授权函的适用对象和工程源码交付范围。缓存题在原有 19 项验收内增加了大容量淘汰、整数类型和诊断样本重复回放检查。对账题在预试的 12 项检查外新增一项，核对数值相同、字符串不同的作业号。表中 24 份为不同版本的历史预试，未写入正式实验账本。第一轮授权题有一次请求未读到完整用量，故不据此估算费用。

表中用时和通过数来自本地记录。发行包未收录原始会话和逐请求日志，无法仅凭发行包复算这些统计量。三轮均未观察到整题失败。耗时增加说明这组配置下的求解开销上升。由于题目经过筛选、同题重复且队列交付方式有变化，这些数据不足以推断未见题通过率或模型间的正确率差异。
