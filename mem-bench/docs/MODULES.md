# 分模块检查指南 · v0.2.8

[快速入口](../README.md) · [本版验收](audits/AUDIT_V028.md) · [测试清单](../tests/modules.txt) · [执行器](../harness/module_check.py) · [配对实验室](LAB.md)

**检查框架本身**用 `check-modules`；评测自己的插件请用 `lab`、`lifecycle-audit` 或 `eval`。两者的通过数含义不同：测试可能是故意喂入一次故障，并断言框架确实把它判为失败。

## 1. 选择模块

在含 `cli.py` 的目录打开终端。使用 CPython 3.11+，标准库即可。需要可写临时目录、创建子进程和本机回环连接的权限。不要在带有生产存储变量 `MEM_BENCH_STORAGE_DIR` 的终端执行。只运行可信的本地副本；发现测试时也会导入 Python 模块。

```console
python -X utf8 -B cli.py check-modules --list
python -X utf8 -B cli.py check-modules dataset --require-all
python -X utf8 -B cli.py check-modules evidence paired stability --require-all
python -X utf8 -B cli.py check-modules judges scoring reports
python -X utf8 -B cli.py check-modules
```

`--list` 单独使用，只核对清单，不执行用例。每个用例必须有且只有一个归属。未列入的新用例、重名、失效 ID、空模块或导入失败都要先处理。运行时可给出一个或多个不同的模块名；不传则按下表顺序全部运行。每模块启动一个新的 Python 进程，用临时密钥路径，不复用上一个模块的解释器状态。测试不会使用你给 `lab` 配置的候选。

| 名称 | 项数 | 什么时候先跑它 | 相关实现 |
|---|---:|---|---|
| `dataset` | 64 | 修改题集、事实组、历史证据、改写或生成器 | [输入校验](../harness/dataset_io.py)、[审计](../harness/dataset_audit.py) |
| `adapters` | 45 | 调整块结构、HTTP、命名空间或插件启动方式 | [协议](../adapters/base.py)、[HTTP](../adapters/plugins/dsh_plugin_template.py) |
| `evidence` | 44 | 召回看似正确，但证据、预算、可见性或引用异常 | [读者截取](../harness/context_tap.py)、[Lab 取证](../harness/probe_evidence.py) |
| `paired` | 26 | 排查更新、遗忘对照、跨案例与重置 | [配对协议](../harness/lab_protocol.py)、[单臂生命周期](../harness/lifecycle.py) |
| `stability` | 30 | 仅部分轮次异常、修复复测或前后差异 | [稳定性](../harness/lab_stability.py)、[比较](../harness/lab_results.py) |
| `judges` | 68 | 校准、仲裁、改写前后及跑次波动 | [校准](../judges/calibration.py)、[诊断](../harness/diagnostics.py) |
| `scoring` | 131 | 严格判定、分层聚合、置信区间、资格 | [计分核](../scoring/metrics_abcde.py)、[独立复核](../tools/recheck_public_results.py) |
| `execution` | 39 | 超时与进程回收、冷启动、安装环境和计量 | [进程](../harness/sandbox.py)、[安装](../harness/install_matrix.py) |
| `reports` | 32 | 跑次清单、报告一致性、父批范围和复验 | [运行管线](../harness/pipeline.py)、[实验记录](../harness/lab_results.py) |
| `integration` | 27 | 发版前核验端到端、专项和检查器自身 | [入口](../cli.py)、[本轮回归](../tests/test_v028_modules.py) |

**归属不等于隔离的依赖关系。** 例如改动 HTTP 协议要同时跑 `adapters execution`；改变来源识别要同时跑 `evidence paired stability reports`。单模块只给出该范围的结论。发版前需要全量回归。

## 2. 查报告和复现失败

默认创建 `work/checks/日期时间-随机串/`。指定 `--runs-dir` 时，传**尚不存在的目录**，不能是已有空目录，也不要放进源代码或题集目录。一个模块结束后立即更新 `modules.json`；同目录的 `模块名.log` 包含该模块逐项输出和失败栈。合并只读取结果，不另跑测试或生成执行日志。日志可能包含本机路径，仅在受控范围分享。

- `state=complete` 表示流程完成，还要看 `passed`、`selected` 和 `counts`。`running`、`interrupted`、`error` 都不是有效验收。子进程启动失败、缺失记录、类级异常和异常退出不能由其他测试的成功抵消。
- `modules.<模块>.items` 按测试 ID 列出 `pass / skip / fail / error`。默认每个选中模块至少有一项实际通过、执行器正常且没有失败或错误才放行；跳过单独列出。加 `--require-all` 后任何跳过也返回 1。
- 退出码：`0` 满足本次条件；`1` 测试或覆盖门槛未满足；`2` 参数、清单、文件、源码或报告不匹配；`130` 捕获执行中断。硬终止可能留下 `running`。不要在检查过程中改动源码或测试。
- 定位例：先在 `evidence.log` 中查非通过 ID，再在项目根运行下面的单条测试。`modules.json` 的 ID 是相对 `tests/` 发现的，直接从项目根运行时补 `tests.` 前缀。

```console
python -X utf8 -B -m unittest -v tests.test_v028_modules.Evidence.test_future_distractor_source_cannot_hide_behind_command
```

## 3. 跨平台验收

Windows 与 Linux/WSL 各有专属项。请在两端解压**同一份**发行包，使用不同的输出目录。在 Windows 端运行第一条，在 Linux 端运行第二条；把两份报告放到同一台机器的相应路径后运行第三条。Linux 建议在其本地文件系统测试，涉及 Linux 隔离的用例要求相应内核能力。

```console
python -X utf8 -B cli.py check-modules --runs-dir work/check-win
python3 -X utf8 -B cli.py check-modules --runs-dir work/check-linux
python -X utf8 -B cli.py check-modules --merge work/check-win/modules.json work/check-linux/modules.json --require-all --runs-dir work/check-all
```

当前清单有 **506 项**。修订 `c56fb35` 的 [Windows 报告](samples/modules_windows.json)记录 495 项通过、11 项跳过，[WSL 报告](samples/modules_linux.json)记录 505 项通过、1 项跳过。[严格合并结果](samples/modules_merged.json)显示 506 项都有通过记录。可在同一源码下复算随包报告。

```console
python -X utf8 -B cli.py check-modules --merge docs/samples/modules_windows.json docs/samples/modules_linux.json --require-all
```

仓库的 GitHub Actions 工作流在 Windows 和 Ubuntu 分别运行完整清单。两个任务只上传各自的 `modules.json`，合并任务核对平台与 Python 3.14 版本后执行严格合并。可在该次工作流的产物中下载 `mem-bench-modules-Windows`、`mem-bench-modules-Linux` 和 `mem-bench-merged`，保留期为 7 天。CI 不使用随包报告作为本次运行结果。

合并要求至少两份不同路径的完整单次报告，不能用子集、历史版、合并产物或中断记录。核对框架版本、源码指纹、清单、逐项结果、计数与通过状态，再按相同 ID 合并：**错误 > 失败 > 通过 > 跳过**。例如同项 Windows 跳过、Linux 通过，则记一次通过；若任一端失败，即使另一端通过也失败。计数不是两个平台通过数之和。严格合并要求每项至少一端实际通过，且各执行进程正常。它本身不要求两种不同操作系统；如 CI 有指定平台矩阵，还须核对输入的 `platform` 和 `python`。

`source_sha256` 绑定实现、清单、测试、题集、评分、启动脚本及测试实际读取的手册和配置，按相对路径和文件字节计算。不要转换换行符。此指纹和 JSON 用于一致性检查，不是签名、远端认证或代码行覆盖率。新增测试时，在 [modules.txt](../tests/modules.txt) 的对应标题下登记一条完整 ID，再跑 `--list` 和相关模块。

## 4. 进一步验证测试是否能发现已知错误

[变异运行器](../tests/mutation_v26.py)只修改临时副本。`check` 验证全部编辑位置唯一、改变有效且变异后的 Python 可编译，并不执行测试。第二条是本版实际执行的定向集合，选择不重复的新输出文件名。省略 ID 会运行全部变异；`full` 对每一个变异执行完整测试，耗时明显更长。

```console
python -X utf8 -B tests/mutation_v26.py check
python -X utf8 -B tests/mutation_v26.py fast M4 N04 X12 X16 X23 X28 I01 I02 I06 A01 A02 A03 A04 A05 --json mutation-audit.json
```

首先验证未变异的相同用例组，之后检查逐个 ID 和跳过集合。至少有一条断言失败才计检出（`killed=true`）；`failure_ids` 和 `error_ids` 分列，只有运行错误不算检出。`0` 所选均检出，`1` 存在未检出，`2` 输入、基线或执行无效。参见[本次定向结果](samples/mutations.json)。历史 M1–M4 四项对照已并入同一运行器，可通过 `python -X utf8 -B tests/mutation_v26.py fast M1 M2 M3 M4` 运行。
