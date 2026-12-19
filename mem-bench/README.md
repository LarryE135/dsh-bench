# mem-bench v0.2.8 · 记忆插件基准测试

**给同一个读者换不同的记忆插件，观察它能否拿到正确、及时、属于当前主体的证据。** 框架负责回放、上下文、作答、判分与计量。比较范围为 `shared_reader_adapter`，不是各产品连同自有模型、提示词和界面的端到端体验。

[模块与文档导航](docs/README.md) · [十模块检查](docs/MODULES.md) · [配对实验指南](docs/LAB.md) · [报告样例](docs/samples/README.md) · [本版验收](docs/audits/AUDIT_V028.md) · [正式评测](docs/LIVE_EVAL_RUNBOOK.md)

在 DSH-Bench 仓库根目录先执行 `cd mem-bench`。下文所有命令均从包含 `cli.py` 的目录运行。这里的分数、题库、运行记录与根目录的 DSH A/B 评测相互独立。

## 先选一条路线

**Windows 快速体验：** 安装 CPython 3.11+，将 ZIP **完整解压**到可写目录，双击 [lab.cmd](lab.cmd)。默认用本地示例跑一次配对实验，自动打开中文报告，不需要 pip、模型或密钥。输出在 `work/lab/日期时间-run-随机串/`，不会覆盖上一次。报告里有故意保留的失败案例；判断安装是否正常请用 [self-test.cmd](self-test.cmd)。

| 你想做什么 | 入口 | 看什么 |
|---|---|---|
| 定位框架模块问题 | `python -X utf8 cli.py check-modules --list` | 10 个模块，按需单跑、整批检查、跨平台按测试 ID 核对覆盖 |
| 确认判分器能识别坏插件 | `python -X utf8 cli.py lab-check` | 1 个正常索引与 10 种故障，11 项 PASS 才表示判定符合预期 |
| 不运行插件，只复核报告 | `lab-verify docs/samples/lab.json` | 根据合成证据重算判定；加 `--strict` 才要求被测项全部通过 |
| 快速找插件的记忆问题 | `python -X utf8 cli.py lab` | 遗忘是否只是窗口淘汰、旧值或别人的值是否混入、旁路字段是否被误删 |
| 发现间歇性问题 | `lab --repeat 3` | 同一实例重复相同输入，列出出错轮次、判定变化和证据漂移；不取平均 |
| 修复后复测并抽查 | `lab-retest --sentinels 5` | 保留问题组合的全部轮次，再查最多 5 组原本通过的组合。改用 `all` 覆盖整个直接父批次 |
| 在 CI 里阻止新增问题 | `lab-diff --strict` | 同一负载逐点对比；新增违规与丢失证据都会拦截 |
| 验证安装、复核 A–E | `self-test`、`eval`、`verify-run` | 下文的五维流程和凭据；配对实验不进入总分 |

**从 v0.2.7 或更早升级**：Lab 与生命周期检查均升级到 v4。新记录逐条区分干扰消息，检测跨隐藏块的残留；严格对比还拦截原有不稳定点新增的漂移轮次或字段。旧报告保留在旧版复核，基准与候选都要在新版同参数重跑。定向复测的 `lab-verify --strict` 必须提供 `--source` 和配套的 `diff.json`。五维评分标尺仍是 v0.2.1。

### 分模块检查框架

完整解压后，在含 `cli.py` 的目录运行。下列命令只用随包测试、合成数据和本机测试服务，不连接你的候选插件。先列清单，再任选相关模块；最后一条跑全套。

```console
python -X utf8 cli.py check-modules --list
python -X utf8 cli.py check-modules evidence paired stability --require-all
python -X utf8 cli.py check-modules
```

控制台首行 `[REPORT]` 指向本次 `modules.json`，同目录有各模块日志。默认允许平台跳过，**不把跳过算作通过**；`--require-all` 要求选中测试逐项通过。Windows 和 Linux 各有专属用例；对完整报告做严格合并的方法见[分模块检查指南](docs/MODULES.md)。这不是被测插件成绩。

### 复现插件问题

**只在第二轮出现的故障**：运行下面三条命令。第一条应返回 0；后两条应返回 1，因为故障示例在第 2 轮的即时遗忘查询中夹带了异主体标签。打开 [三轮样例](docs/samples/lab_repeat.html) 或查看新目录的 `index.html`。命令中的新输出目录不能已被占用。

```console
python -X utf8 cli.py lab-check
python -X utf8 cli.py lab --case 0 --budgets 64 --repeat 3 --preset intermittent --strict --runs-dir work/flaky
python -X utf8 cli.py lab-verify work/flaky --strict
```

**拿包内记录演练复测**：下面重跑 2 个原问题组合，并抽查 2 个原通过组合；未覆盖的另 4 组不会被当成通过。要覆盖全部 8 组，用 `--sentinels all` 并换新目录。下面不加 `--strict`，检查流程是否能执行、复核，而非要求示例全部通过。

```console
python -X utf8 cli.py lab-retest docs/samples/lab.json --before-id ref-full-state-memory --preset full --sentinels 2 --runs-dir work/spot
python -X utf8 cli.py lab-verify work/spot --source docs/samples/lab.json
```

**区分遗忘与未召回**：下面例子中，保留组在同主题干扰后也未命中，因此遗忘组空结果为“证据不足”。

```console
python -X utf8 cli.py lab --preset full --case 3 --seed 20261212 --budgets 64
```

**先保护测试数据**：在新的终端使用一次性测试目录。若环境中设置了 `MEM_BENCH_STORAGE_DIR`，五维运行、自检、专项及涉及本地持久层的 Lab 会拒绝启动。不要把已有数据目录交给测试进程，或用 `--plugin-env` 覆盖框架管理的存储。第三方服务自行配置的数据库仍需你隔离。

**接自己的插件**：先用下面两条标准库示例验证子进程接线，再替换选择器与模块目录。仅连接可信、可清空的测试实例，实验会反复 `reset` 和写入。Windows 普通子进程不是系统沙箱。

```console
python -X utf8 cli.py lab --plugin-subprocess indexed_memory:IndexedMemory --plugin-path examples --strict
python -X utf8 cli.py lab --plugin-subprocess recent_memory:RecentMemory --plugin-path examples --profile deep
```

[配对实验指南](docs/LAB.md)包含定向复测、跨版本对比、PowerShell 自动化、退出码与判定边界。下面仍是原有的五维评测流程。

## 1. 第一次运行五维评测

使用 **CPython 3.11+**，推荐已验证的 3.14。内置离线评测只用标准库，不用 pip、模型下载或 API Key。解压后进入包含 `cli.py` 的目录。以下命令用 `python`，Linux 可改为 `python3`，Windows 也可用 `py -3`。请使用本地可写目录，完整回归需要允许本机回环连接。

```console
python -X utf8 cli.py self-test
```

Windows 也可双击 `self-test.cmd`。看到 `[PASS] Offline self-test` 并返回 0 即可。它在临时目录做预检、标尺夹具、11 项 Lab 校准、生命周期正负对照、五系统共 250 份判词与账本核验，之后清理。自检刻意跳过安装测试，且包含预期失败的负对照。

**想保留报告**，运行下面的公开基线流程。每次新测换一个空的 `--runs-dir`，不要将输出放在 `datasets`、插件源码或正式私有题库内。已有评测结果不会自动覆盖。

```console
python -X utf8 cli.py preflight
python -X utf8 cli.py audit-dataset --structure-only   # 公开集只作结构检查；正式独立题集去掉该开关
python -X utf8 cli.py eval --runs 3 --bootstrap 1000 --runs-dir work/public-01
python -X utf8 cli.py verify-run work/public-01/smoke_leaderboard.json
python -X utf8 tools/recheck_public_results.py work/public-01
```

打开 `work/public-01/smoke_leaderboard.html`，点击系统名展开各跑、题型、预算和缺测原因。Markdown 便于审阅，JSON 便于自动化。保留同目录的 `*.receipt.json` 和各系统子目录。`smoke-test` 与 `eval` 是同一命令。仅检查流程时可用 `--runs 1 --bootstrap 100 --no-real-install-smoke`；此时缺 E 或总分是正常现象。

### 怎样读结果？

- 沿用 **v0.2.1 标尺**：A 状态准确 25%、B 证据检索 25%、C 有据作答与边界 30%、D 成本效率 10%、E 安装兼容与迁移 10%。专项不额外加减分。缺证据时保留“未测”“未达效果”“不计算”，不强行给总分。
- 每系统每跑 29 道主集题、1 道跨主体审计题、4 × 5 道迁移题。三跑共 150 份计划答卷，五个内置系统共 750 份。重复跑不等于增加独立事实组。全负载严格通过数含迁移题；配对差值只看主集与审计集，单位是百分点。不要用前者直接减出后者。
- **改写诊断不计入总分。** 主集只在显式关联的原题和改写上比较完整证据率（公开集每跑 4 对）。`paraphrase_drop` = 原题率 − 改写率；重复波动取两侧各自跨跑极差的较大值，不把固定措辞差异算作不稳定。没有配对或任一跑缺配对证据时，相关率为 `null`，不会改用未配对题；单跑不能估计波动。可在 `paraphrase_stability` 核对每跑分母和状态。
- 置信区间按独立事实组分层重采样；同一配对共享索引。点估计缺失或存在不可计算的重采样时，区间显示“不可判”。`indeterminate` 表示配对区间包含零，不代表等价。`bootstrap_plan` 给出抽样次数、规模和索引摘要。
- 默认离线读者和裁判是规则实现；本地安装探针不是跨环境认证；折算 CNY 不是实付账单。公开集规模小且可见，`formal_independence_ready=false` 是预期的，**不能据此发布产品排名**。注册表的 20 个项目只是候选清单。内置五系统中有特意构造的黑盒与泄漏负对照。

## 2. 接入自己的插件

先运行外部示例。它按主体倒序返回最近记录，无状态快照、无持久化，也没有实现选择性遗忘。评测会自动加入标准 RAG 作为成本与配对参考。

```console
python -X utf8 cli.py preflight --plugin-subprocess recent_memory:RecentMemory --plugin-path examples
python -X utf8 cli.py eval --plugin-subprocess recent_memory:RecentMemory --plugin-path examples --runs 1 --bootstrap 100 --runs-dir work/example-01
python -X utf8 cli.py verify-run work/example-01/smoke_leaderboard.json
```

1. 复制 [recent_memory.py](examples/recent_memory.py) 到自己的源码目录，实现 [MemoryPluginAdapter](adapters/base.py)，保留无参构造函数，设置唯一 `plugin_id` 和准确版本。`--plugin-path` 指向含模块或顶层包的目录；`module:Class` 不带 `.py`。组合候选时重复 `--plugin-subprocess`，同批共享搜索路径，勿重名。
2. `reset(namespace)` 清空并选中测试命名空间；`ingest_turn` 写入按时间回放的原始消息；可实现 `trigger_maintenance`。`retrieve(subject_id, query, budget_tokens)` 只返回当前主体的 `RetrievedChunk` 序列。每个块须有非空字符串 ID、字符串正文和合规的布尔标记；无命中请明确返回空列表。HTTP 空结果为 `{"chunks":[]}`，应用层报错、重复 JSON 键或非有限数不能当成空召回。详见[接口约定](docs/TECHNICAL_SPEC.md#51-插件接入方式)。**仅连接隔离的测试实例，预检与诊断也会调用 reset 和写入。**
3. 白盒实现独立 `snapshot_state` 和 `get_frozen_state_mapping`；黑盒显式设置 `supports_state_snapshot=False`，两者返回 `None`。不要拿问答代替状态读取。HTTP 冒烟使用 `--plugin-url`、`--plugin-id`，白盒再加 `--state-mapping`，请求结构见 [HTTP 模板](adapters/plugins/dsh_plugin_template.py)。`--adapter pkg:Class` 仅用于可直接导入、完全信任的进程内调试，不使用 `--plugin-path` 添加导入路径。
4. 需要模型调用的插件应实现 `configure_metering`，通过评测端代理计量。使用实际模型前核对上游、部署版本及费用。离线测试无需设置这些选项。
5. **普通子进程不等于操作系统隔离。** Windows 对本机安装探针和插件子进程使用作业对象清理后代，不能据此接入不受信任的代码。 `--plugin-jail auto` 在 Windows 或无法建立 Linux 隔离的环境可能使用普通进程并警告，仅运行可信代码。要求隔离时用 `--plugin-jail require`；正式模式强制隔离，不支持的平台会拒绝。不要让插件路径包含评测器、私有材料、结果或密钥。

## 3. 定位问题与接入 CI

```console
python -X utf8 cli.py full-audit --runs-dir work/diagnostics
python -X utf8 cli.py lifecycle-audit --seed 20261206 --cases 8 --budget 128 --runs-dir work/life
python -X utf8 cli.py lifecycle-audit --plugin-subprocess recent_memory:RecentMemory --plugin-path examples --budget 512 --strict --runs-dir work/life-wide
python -X utf8 cli.py full-audit --adapter adapters.baselines:FullStateMemoryAdapter --strict --runs-dir work/positive
```

第三条应返回 **1**：没有遗忘能力的示例被正确识别；第四条是正对照。默认诊断含弱基线，不适合直接当作全绿的 CI。对自己的候选使用 `--strict` 并读取 `failed_checks`、`execution_errors` 或 `by_stage`。

- `full-audit` 输出 `diagnostic_scorecard.json/.md`，包含契约、并发隔离、长跨度、级联失效、位置偏差、不可信内容干扰、说话人归属、流程与限制、预算曲线和生命周期。跨度检查要求各档全命中且不超限；预算曲线用可见前缀的 AUBRC ≥ 0.75 判断，另列原始返回超限次数，两者不是同一个指标。
- `lifecycle-audit` 输出 `lifecycle_audit.json`。`mb-lifecycle-v4` 按消息检查来源，识别未来来源及同批其他案例的标记或引用。每例 14 个观测点：写入、独立字段与同伴前测、更新；即时与干扰后各查目标、独立字段和同伴；重学后重置，再分别查三者。前测没有完整通过或同一时点丢失对照时，空结果为 `inconclusive`。检查返回文本、标识字段中的合成编号和可识别的来源引用；正向命中只看实际可见的完整编号。单独运行该专项时，异常或中断会保存位置和此前的直接失败，不把临时通过写成成绩。它没有匹配的保留分支，不替代 Lab。建议在 128 和 512 两档复测。黑盒检查**不证明底层介质被擦除**。
- 进一步排查可用 `span-scale --tiers 20,200,1000 --budget 256`、`concurrency-audit --mixed`，有持久存储的子进程可加 `--cold-restart`。`python -X utf8 cli.py --help` 列出全部入口。

## 4. 复验、恢复与发布

- `verify-run` 检查三种报告的本地回执、逐系统清单及已承诺文件、计量链末端、题目覆盖和严格通过数，不调用插件。需要**原评测密钥和完整运行树**。密钥默认在 `~/.local/state/mem-bench/harness_secret.key`，可用 `XDG_STATE_HOME` 或 `MEMBENCH_HARNESS_KEY_FILE` 指定受控位置；`MEMBENCH_HARNESS_SECRET` 优先。妥善保管，不随报告公开。验真不是第三方认证，也不独立复算全部 A–E。
- `tools/recheck_public_results.py` 不依赖评测密钥，独立核对**默认五系统、三跑、1,000 次重采样**的逐题通过、覆盖、成本、D 和四组配对区间。不适用于自定义系统或正式封存评测。也可传入含历史结果的原 v0.2.3 ZIP。包内样例是聚合展示，不是可验真的运行树。
- 续跑：在**原命令**后加 `--resume`。只重判已保存答卷：改加 `--rejudge-only`，正式重判需要新签审。两者互斥；须保留原密钥、题集、插件、参数和环境。建议先备份整棵运行树。不同版本请新建目录，不复用旧回执。不要对同一目录并行运行两个批次。
- 自定义试题放在公开题集以外，先 `audit-dataset --dataset 文件路径`。`audit-dataset` 输出 `qualification_status`：仅 `formal_ready`（结构门与 `formal_independence_ready` 同时为真）打印 `PASS` 并退出 0；`structure_only` 打印 `STRUCTURE-ONLY` 并退出 1，非正式兼容才显式加 `--structure-only`；`failed` 打印 `FAIL` 并退出 1。公开集预期为 `structure_only`。指定 `eval --suite 文件路径` 默认进入正式校验，仅开发试跑才加 `--skip-calibration-gate`。不要重新生成随包公共清单。正式模式需按[正式手册](docs/LIVE_EVAL_RUNBOOK.md)配置 Linux 隔离、独立私有素材、在线裁判校准、安装与资源凭据、签审等，至少三跑且正好 10,000 次重采样。**退出 0 不代表可以发布**，以 `publication_ready`、`batch_status` 和候选资格为准。

| 退出码 | 含义与处理 |
|---|---|
| 0 | 完成；普通诊断的负面发现不影响退出码，正式状态仍可能待签审。 |
| 1 | 检查或门槛未通过、专项执行出错，或严格模式下专项有失败项。 |
| 2 | 参数、输入、配置、隔离或插件初始化问题；检查错误信息。 |
| 3 | 运行清单、回执或原始证据验真失败；不要继续复用该批。 |
| 4 | 评测基础设施故障令整批失效；修复后换新目录重跑全部候选。 |
| 130 | 分模块检查、Lab 或单独运行的生命周期专项被中断；请检查不完整记录，换新目录重跑。 |

完整回归：`python -X utf8 -m unittest discover -s tests -v`。Windows 上需要 Linux 命名空间、procfs 或特定符号链接权限的测试会标明跳过原因。历史版本说明仅作沿革参考；当前流程以本页、[本版验收](docs/audits/AUDIT_V028.md)与[正式手册](docs/LIVE_EVAL_RUNBOOK.md)为准。
