# 记忆基准 · 模块与文档导航

[快速开始](../README.md) · [配对实验](LAB.md) · [框架回归](MODULES.md) · [样例索引](samples/README.md) · [v0.2.8 验收](audits/AUDIT_V028.md)

## 先选任务

在 `mem-bench/` 中运行，使用 Python 3.11+。离线命令只需标准库。

| 任务 | 运行方式 | 看什么 |
|---|---|---|
| 验证本机安装 | `python -X utf8 -B cli.py self-test` | 退出 0 表示内置正负对照按预期工作 |
| 评测记忆插件 | `python -X utf8 -B cli.py lab` | [配对实验](LAB.md)：同一负载下比较保留与遗忘；样例含故意失败 |
| 查看五维评分 | `python -X utf8 -B cli.py eval --runs-dir work/five` | [标尺](../spec/rubric_v0.2.1.md)与[实现说明](../DEVIATIONS.md)；每次用新目录 |
| 回归框架代码 | `python -X utf8 -B cli.py check-modules --list` | [十个模块](MODULES.md)和[测试 ID](../tests/modules.txt)；去掉 `--list` 才实际跑测试 |
| 准备正式评测 | 按[实测手册](LIVE_EVAL_RUNBOOK.md)配置环境 | 另需[独立封存题集](../SEALED_MANIFEST_INTERFACE.md)、校准裁判和签审，不要将私有素材放进仓库 |

## 修改代码时从哪里看

下列模块名可以直接传给 `check-modules`。同一实现可能影响多个模块，测试 ID 只登记一次。

| 环节 | 回归模块 | 代码与约定 |
|---|---|---|
| 准备数据 | `dataset` | [公开题集](../datasets/dev/main_suite.json)、[输入校验](../harness/dataset_io.py)、[审计](../harness/dataset_audit.py) |
| 接入插件 | `adapters` | [接口](../adapters/base.py)、[HTTP 约定](TECHNICAL_SPEC.md#51-插件接入方式)、[索引示例](../examples/indexed_memory.py)、[窗口示例](../examples/recent_memory.py) |
| 执行与计量 | `execution` | [执行流程](../harness/pipeline.py)、[安装与兼容](../harness/install_matrix.py)、[服务配置示例](../deploy/batch1_adapter_profiles.yaml) |
| 检索与生命周期 | `evidence paired stability` | [读者预算](../harness/context_tap.py)、[采证](../harness/probe_evidence.py)、[配对协议](../harness/lab_protocol.py)、[生命周期](../harness/lifecycle.py)、[轮次差异](../harness/lab_stability.py) |
| 判分与统计 | `judges scoring` | [裁判校准](../judges/calibration.py)、[计分核](../scoring/metrics_abcde.py)、[独立复核](../tools/recheck_public_results.py) |
| 复验与交付 | `reports integration` | [入口](../cli.py)、[实验复核](../harness/lab_results.py)、[五维验真](../harness/verification.py)、[模块执行器](../harness/module_check.py) |

## 版本与历史

- 分模块验收：[v0.2.8](audits/AUDIT_V028.md)。此前的实验记录：[v0.2.7](audits/AUDIT_V027.md) · [v0.2.6](audits/AUDIT_V026.md) · [v0.2.5](audits/AUDIT_V025.md) · [v0.2.4](audits/AUDIT_V024.md)。
- 历史说明：[v0.2.3](history/V023_NOTES.md) · [v0.2.2](history/V022_NOTES.md) · [早期里程碑](history/PROJECT_PROGRESS.md) · [首轮修复](history/AUDIT_FIXES.md) · [第二轮](history/ROUND2_FIXES.md) · [第三轮](history/ROUND3_FIXES.md)。
- 早期版本的命令、题量与回归数据只作溯源，现行入口以[快速开始](../README.md)为准。历史报告不跨版本复用。
