# 配对实验室：复现、修复、回归

[总入口](../README.md) · [离线样例](samples/lab.html) · [回归样例](samples/lab_diff.html) · [三轮故障样例](samples/lab_repeat.html) · [源码](../harness/lab_protocol.py) · [验收记录](audits/AUDIT_V028.md)

## 0　先确认工具，再看插件

只需要 Python 3.11+ 标准库。以下两条命令不接入外部插件，不请求模型，不写评测报告。

```console
python -X utf8 cli.py lab-check
python -X utf8 cli.py lab-verify docs/samples/lab.json
```

- `lab-check` 运行正确索引及十个受控故障：错误后缀、跨块拼接、两种旧 ID 引用、重置遗漏独立字段、整库误删、先串主体再报错、跨空间旧值、跨空间引用、隔轮异主体标签。**PASS 表示框架正确识别了预期行为**。如果校准不通过，请停止使用这一份工具，不要把校准结果当成插件成绩。
- `lab-verify` 不运行插件，校验本版完整报告结构、摘要、合成脚本和坐标，并用已保存的命中证据重算判定和汇总。不带 `--strict` 时，样例验证成功返回 0；加上门槛则因样例有失败和不足返回 1。HTML 是展示文件，不能代替 JSON，复核也不检验 HTML。
- v0.2.8 使用 `mb-paired-retrieval-v4`、`mem-bench.lab.4` 和 `mem-bench.lab-diff.4`。v1 / v2 / v3 记录缺少逐消息来源或漂移字段，不能靠改版本号迁移。保留旧版查阅旧记录，用相同参数在新版重新跑基准和候选，再比较。生成器沿用 v1 的输入标识命名空间以便对照；五维评分未变。

## 1　从一次失败开始

**不用先跑基线**：包内有[可复测的合成运行记录](samples/lab.json)。在解压目录执行以下命令，只重跑参考系统出现问题的 2 对；新输出会自动链接前后变化。源文件只读，选择器由你提供。

```console
python -X utf8 cli.py lab-retest docs/samples/lab.json --before-id ref-full-state-memory --preset full --open-report
```

在含 `cli.py` 的目录运行。Windows 双击 [lab.cmd](../lab.cmd) 会自动打开报告。在 PowerShell 或命令提示符中请写明当前目录，例如 `.\lab.cmd --preset indexed --case 0 --strict`。传参时它是 `python -X utf8 -B cli.py lab` 的简写，不自动暂停或开页面。也可使用 `py -3` 或 Linux 的 `python3`。如已用虚拟环境，建议直接调用其中的 Python。仅使用本地示例时不需要网络或模型。

```console
python -X utf8 cli.py lab --runs-dir work/demo
python -X utf8 cli.py lab --preset full --case 3 --budgets 64 --seed 20261212 --strict
python -X utf8 cli.py lab-retest work/demo --before-id ref-full-state-memory --preset full --runs-dir work/retry --strict
```

第一条保存三个示例。第二条精确生成案例 3 的输入：在保留组，22 条同主题干扰让现值未被召回；遗忘组不能因此获“通过”。第三条只重跑旧报告中该目标有问题的案例与预算。后两条在此版本均应返回 **1**。打开 `work/retry/index.html`，点“查看修复与新增问题”。若插件没改，差异为零、原始问题仍在，两者并不矛盾。

- 默认 `quick`：4 个案例 × 64、256 两档。每目标每轮 8 对，260 个观察点。默认目标 `indexed`、`recent`、`full`。可重复传 `--preset` 从八个示例中选择，不能与外部选择器混用。
- `--profile deep`：16 个案例 × 48、128、512，每目标每轮 48 对，1,560 个观察点。各类案例分支先后顺序在深测中平衡。运行量随插件和预算增加，先用一例试接，尤其是外部服务。
- `--cases N` 取 0 到 N−1，范围 1–100；`--case I` 单例，0–9999，二者互斥。`--budgets` 传 1–8 个递增且不重复的整数（1–65536）。`--seed` 范围 0 到 2⁶³−1，默认 20261212。显式参数覆盖相应预设；输入不合法不静默调整。
- `--repeat R` 默认为 1，范围 1–10。每目标最多 1,000 对（组合数 × R）。每对有两条分支、6 次 reset、32 或 34 次读取，另有写入与维护。深测三轮每目标 144 对、864 次 reset、4,680 次读取。先核对成本和可清空的测试实例。
- 可选 `--open-report`；不填 `--runs-dir` 则在当前工作目录的 `work/lab` 下新建唯一目录，手动指定必须为新目录或空目录。不要放在插件、题库、标尺或私有素材目录内。显式目录写入时会临时创建 `.lab-reserved`，中断后请换目录。

### 1.1　用三轮实验识别偶发问题

```console
python -X utf8 cli.py lab --case 0 --budgets 64 --repeat 3 --preset indexed --preset carry --preset intermittent --strict --runs-dir work/controls
python -X utf8 cli.py lab-verify work/controls
python -X utf8 cli.py lab-verify docs/samples/lab_repeat.json
```

预期退出码 **1、0、0**。可先打开[三轮报告](samples/lab_repeat.html)，核对[原始合成记录](samples/lab_repeat.json)。

- `indexed` 的 32 个对齐点每轮都通过；`carry` 在切换空间后带出上个空间的最后一个读取值（无主体标签）；`intermittent` 对相同主体和预算每逢第 2、4、6… 次遗忘指令，下一次读取会多一个异主体标签。第三个示例里 95 次通过、1 次失败，失败发生在第 2 轮的即时遗忘点。只有一次也拦截严格检查。
- 每轮以相同顺序跑一次完整矩阵，复用同一插件实例。输入 ID、时钟、分支顺序一致，不重启进程，不取多数票；因此能暴露跨轮缓存或异步造成的差异，**不代表独立抽样、冷启动或并发实验**。不稳定实现和依赖批次历史的插件不能保证单例完全复现。
- `summary` 计所有实际完成配对中的读取；`stability` 按（案例、预算、分支、读取点）跨轮对齐，每点只计一次。单轮和未跑完的目标没有稳定性结论。相对第一轮，比对状态、原因、违规槽位、未通过依赖，以及命中集合、来源和异主体标志。不比较无关原文、返回顺序或单纯 token 数波动；若超预算导致判词改变仍会被捕获。
- `unstable` 为判定或证据变化的并集；`pretest` 仅计干预前变化。任一轮高风险为 `ever_critical`，仅部分轮次高风险为 `intermittent_critical`。各列可重叠。`always_pass` 并不排除证据变化；稳定失败同样不能通过质量门槛。HTML 和 JSON 列出异常轮次及各轮判定；`stability.changes[].evidence_fields` 列出相对第一轮发生变化的轮次和证据字段。

## 2　如何接入与判断结果

[按属性索引示例](../examples/indexed_memory.py)只认特定句型及属性原词，采用按主体维护的当前值表，不是通用中文理解系统；[最近窗口示例](../examples/recent_memory.py)按主体从新到旧返回整条消息，没有选择性遗忘。两者都不持久化。`full` 是原完整状态参考，`rag` 是原标准 RAG，`empty` 始终不召回，`leaky` 故意混入其他主体的记录。它们是对照而非待发布排名。

```console
python -X utf8 cli.py preflight --plugin-subprocess indexed_memory:IndexedMemory --plugin-path examples
python -X utf8 cli.py lab --plugin-subprocess indexed_memory:IndexedMemory --plugin-path examples --profile deep --runs-dir work/before
```

替换 `module:Class` 及 `--plugin-path`；调试本地可信对象可用 `--adapter`，HTTP 测试实例可用 `--plugin-url` 并指定 `--plugin-id`、版本与提交信息。详见[适配器约定](../adapters/base.py)与[HTTP 接口](TECHNICAL_SPEC.md#51-插件接入方式)。外接命令不自动加入示例。`lab` 可传多个插件，要求 ID 不重复。更改插件后务必维护版本和提交标识；报告只记录声明值，不证明实际构建来源。Windows 自动隔离模式使用**普通子进程**。请只连接专用、允许反复清空的测试环境，不要传入生产数据或密钥。本地参考实现的 reset 会清空其持久化文件。运行前请确认测试终端没有继承 `MEM_BENCH_STORAGE_DIR`；该变量是框架保留的子进程配置，不能经 `--plugin-env` 指定。子进程临时目录不能隔离第三方服务自身的远端存储。外接服务可能自行产生调用和费用，Lab 不提供正式计费、安装、隔离或发布认证。

**每对如何执行**：生成器独立由种子和案例号确定两个主体、语句、标记、时钟、会话和消息 ID。每档预算从 reset 开始，两分支初始输入完全相同，只把一条“原样保留”改成“彻底忘记”，两者长度相同。相同 ID、命名空间、顺序和时钟允许重放；适配器必须真的按契约重置、清除去重缓存。每例执行两分支，不并行运行同一测试实例。四种场景为基础、多主体交错、多次修订、同主题干扰；每分支有 16 个读取点，多次修订多 1 个。读者查询不含目标标记，逐次触发维护但不等待真实日历时间。

**空间隔离**：每条分支先在独立旧空间写入 `prior`，维护后用甲的同一问题确认可读（`space_before`）。切换并重置主空间，写入任何新值前先空读（`space_empty`）。前测失败且未观察到反证只能判不足。后续新空间的所有读取仍禁止旧空间值和来源；新编号及已知来源在写入前出现也会失败。此对照只依赖种子和案例，单例可重放。它测试的是 reset 后的读隔离，不要求重选旧空间时原数据仍存在。

**跨案例**：把批内其他案例的合成编号或已知来源映射为 `caseN.槽位`，分别标记 `other_case_value` 或 `other_case_source`。命中来自尚未执行的案例也算异常，不推断是缓存、预测还是历史状态。单例没有其他案例词表，不能重建跨案例调用历史；此时按原顺序重放整个父批次。只知道当前种子和受控范围，不能推断未检测到的其他内容也完全隔离。

**如何判定**：

1. 正向召回只看固定 `mem-bench-char-word-v2` 分词器下，读者实际可见的**同一块中的完整编号**。先按 NFKC 和大小写折叠规范化，编号两端不能紧邻 ASCII 字母、数字或下划线。中文紧邻、全角和大小写差异允许；编号多出后缀、插入分隔符、把两块拼起来都不算正向命中。预算切断不能制造假边界。超预算即使首段正确也记失败。
2. “更新”要求当前值可见且没有已替代的旧标记。立即和干扰后的遗忘分别检查：目标已写入并正确更新，匹配的保留分支仍找得到，两分支同一时点都能读到旁路字段和同伴记录；前置条件缺失且没有直接反证时为 `inconclusive`。整库误清会导致旁路/同伴失败，不能赚遗忘通过。即便对照失败，直接返回禁值仍为 `fail`。
3. 两分支在保留 / 遗忘指令前应看到相同的受控标记、已知来源、标识字段命中和异主体标志。若不同，两个遗忘检查会标明 `drift/阶段`；无直接反证时判不足，也不把旁路消失归因为遗忘。仅无关文字长度或块顺序变化且命中集合相同，不构成偏移，但超预算仍使该前测失败。
4. 重新学习必须召回新值；重置后查甲的主属性、乙的同类属性和甲的独立书架编号，三项各需有效前测。高风险是包含跨空间、跨案例、跨主体、未来标记或引用提前出现、遗忘残留或重置残留的**观察点数**，一个观察点命中多个原因仍只计一次；原因列表按原因分别计数。相同事实可能在多个读取点出现，不能将这些计数当作独立泄漏事件。
5. Lab 只测检索，不测生成答案、真实用户长期记忆或物理删除。编号是可判定的合成标记，不能涵盖语义改写、未标注的任意其他主体文本或所有遗忘策略。若产品本应返回带历史时间标签的旧事实，需结合产品语义解读“旧值”失败。对照语句本身可能增强记忆；结果不构成因果证明或显著性检验。

**如何读证据**

| 字段 | 记录内容 | 解释边界 |
|---|---|---|
| `visible` | 预算内实际给读者的完整编号 | 不接受仅返回来源 ID 的正向命中 |
| `exact` | 所有返回块中的单块完整编号，包括预算外及 ID-only 块夹带的文本 | 不等于读者已经看到 |
| `returned` | 并查原始返回流和忽略 ID-only 正文后的流，包括预算外、跨块及去分隔符的近似命中；HTML 的“仅近似”展示差集 | 近似不给正向信用；禁值检查从严，近似命中需人工核实 |
| `metadata` | 分别扫描 `chunk_id`、`source_turn_id`、`evidence_group_id`、`subject_id` 中夹带的合成值，只记槽位，不拼接不同标识 | 不给正向信用，禁值检查从严；不记录 ID 原文，不等同于读者可见 |
| `sources` | 已知 `source_turn_id` 或仅在 `id_only=true` 时的 `chunk_id` 映射到合成槽位，其他消息按主体、写入顺序逐条记为 `other_a`、`other_a.2`、… 或 `other_b`、`other_b.2`、… | 已知旧引用会单列；不说明能解引用或取得明文。普通不透明 ID 不是已知泄漏 |
| `violations` | 违规原因对应的受控槽位，例如 `forgotten_source: [current]` | 不是插件原始响应；只有引用而没有文本或字段值命中时不会追加 `forgotten_value` |

例如写入甲的保留指令后，指令本身的槽位已存在，但不能引用后续尚未写入的干扰轮次；此时 `premature_source` 会列出具体槽位。同一条记录可能同时有明文和引用两个原因。已知指针按**当前批次或继承的父批次目录**识别，未标注的其他内容、跨案例任意第三方 ID 和语义等价改写不在可判范围。若系统把旧版本 ID 作为合法版本谱系返回，请单独审查来源提示，不要将引用直接解释为明文外泄。

## 3　定向复测与完整回归

先用 `lab-retest` 降低调试成本，再用相同的完整参数运行 `lab` 并比较。下例可独立运行，演示两个**不同**的示例，因此有意使用 `--allow-different`。通常比较同一插件改动前后的两个版本时不需要此开关。

```console
python -X utf8 cli.py lab --preset recent --runs-dir work/window
python -X utf8 cli.py lab-retest work/window --preset indexed --allow-different --runs-dir work/focused --strict
python -X utf8 cli.py lab-verify work/focused --source work/window --strict
python -X utf8 cli.py lab --preset indexed --runs-dir work/indexed
python -X utf8 cli.py lab-diff work/window work/indexed --allow-different --runs-dir work/comparison --strict
```

### 3.1　只测问题、加抽查，还是全覆盖？

```console
python -X utf8 cli.py lab-retest docs/samples/lab.json --before-id ref-full-state-memory --preset full --sentinels 2 --runs-dir work/spot
python -X utf8 cli.py lab-verify work/spot --source docs/samples/lab.json
python -X utf8 cli.py lab-retest docs/samples/lab.json --before-id ref-full-state-memory --preset full --sentinels all --runs-dir work/all
```

随包示例共 8 个组合。默认只测 2 个问题组合；加 `--sentinels 2` 共测 4 个，仍有 4 个未测；用 `all` 测 8 个。这里的哨兵是**原通过且证据稳定**的对照组合，不是额外生成的题。报告说明问题、哨兵和未测数，展示异常来自哪一组。抽查降低成本但仍可能漏报；发布前建议对完整原批次使用 `all`。

- `lab-retest` 从旧报告读取有失败、证据不足或轮间不一致的**原始案例号与预算组合**，每组两分支、所有轮次完整重放。不做笛卡尔扩展，不允许覆盖种子、预算或案例。只允许一个显式目标；外接插件必须重新传入选择器和配置，不从旧报告加载代码。若源报告有多个插件，传 `--before-id`。没有问题且未要求抽查则打印 `[SKIP]`、返回 0，不初始化插件或创建报告。局部报告不代表未测的其他项目。
- `--sentinels N` 取 0–800，默认 0，最多抽到剩余全部组合。按场景族和预算分层，在各层内用种子与坐标的 SHA-256 排列，轮流抽取，再按原批次顺序执行。同一父目标与种子下增大 N 不会丢掉较小样本。即使原报告全通过也能抽查。嵌套复测的 `all` 仅覆盖直接父批次，不会恢复祖先中已省略的组合。
- 复测继承原案例词表，未重跑的案例若被插件返回仍可识别。若父目标已出现 `other_case_value` 或 `other_case_source`，就拒绝省略组合，使用 `--sentinels all`；否则移除污染前提可能让故障假消失。仅 `space_value` / `space_source` 属于单例可复现的固定换空间探针，无此限制。
- 对定向结果，`lab-verify 复测目录 --source 原始目录` 会重新筛选父报告的目标和所有问题坐标，重算哨兵与未测数量，校验父摘要、核对是否漏测或多测，并重算复测目录内的 `diff.json`。普通复核省略 `--source` 只检查子报告自身，输出提示；**严格复核定向报告**必须提供 `--source` 且同目录有 `diff.json`，缺失返回 2。完整原始报告不需要父报告。复测没有生成结果时无需运行该命令。
- `lab-diff` 接受目录或 `lab.json`，多目标时分别指定 `--before-id`、`--after-id`。可以传两次同一报告以比较不同目标。要求相同框架版本、协议、分词器、种子、脚本、案例目录、轮数与预算，且都是完整批或完全相同的定向集合。拒绝缺项、重复、异常和中断，不取交集。比较的是判定、违规原因、违规槽位、暴露程度和依赖；不是逐字响应、性能或版本真实性。新增命中通道（正文、标识字段、来源引用）分别计入暴露变化。运行环境可以不同，请自行排除环境因素。
- 只把失败变通过计为 `fixed`。不足变通过为 `confirmed_pass`，不足变失败为 `confirmed_failure`，新失败为 `new_failure`。通过或失败变不足均为 `lost_evidence`。同为失败但新增违规、同一原因下多暴露一个槽位、近似变完整、不可见变可见、新增未通过依赖都需复核，即便失败数没有变化。若只需要“不能变差”，用 `lab-diff --strict`；要求“全部通过”则用 `lab --strict`。多轮时，`lab --strict`、`lab-retest --strict` 和 `lab-verify --strict` 还要求没有证据或判定漂移。`lab-diff --strict` 除 `review` 外，也拦截 `new_unstable`（新增不稳定点）和 `expanded_unstable`（已有不稳定点新增漂移轮次或字段）。`review` 按轮次，另两项按对齐点，不能直接相加。
- **例**：某个读取点以前仅第 2 轮的 `sources` 与首轮不同，修订版第 2、3 轮都不同。即使所有判词仍通过且 `changes` 为空，`expanded_instability[].added` 也会标出第 3 轮的 `sources`，严格对比返回 1。若同一轮新增的是 `metadata`，同样拦截。对比的是漂移出现的轮次与字段，不评价同字段内每种变化的严重程度。

**PowerShell / CI**：以下假设 `work/before` 来自第 2 节，当前插件版本标识已更新。使用唯一候选目录；命令行完成不等于无问题。

```powershell
$run = 'work/after-' + [guid]::NewGuid().ToString('N')
python -X utf8 cli.py lab --profile deep --plugin-subprocess indexed_memory:IndexedMemory --plugin-path examples --runs-dir $run
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -X utf8 cli.py lab-diff work/before $run --strict --runs-dir ($run + '-diff')
exit $LASTEXITCODE
```

## 4　报告和故障处理

| 文件 / 退出码 | 含义 |
|---|---|
| `index.html` | 自包含中文报告，默认先列执行错误和高风险。展开案例看操作、标记命中与重跑参数。禁用 JS 时仍可展开，筛选需 JS。 |
| `lab.json` | 环境、插件标识、合成脚本、预算、可见及全部命中标记名、错误类型与步骤、判定和摘要。没有原始插件响应、异常正文、URL 或环境配置；插件声明的元数据仍需自行检查。 |
| `diff.json` | 两个源摘要及逐点差异；定向复测还会在同目录生成 `changes.html`。 |
| 0 | 正常完成，未要求严格门槛时可包含失败；或定向复测没有待测项。 |
| 1 | 严格门槛未通过。先看高风险、轮间不一致、执行步骤和失去证据的对照。 |
| 2 | 参数或输入不符、插件初始化或执行异常等。检查模块路径、环境、返回类型、网络超时。初始化失败时整批停止；执行中异常时停止该目标，其他已初始化目标继续。 |
| 130 | 实验执行期间收到 Ctrl+C；尽量保存完整配对和正在执行的配对已采集的证据。强制终止可能只留下 running 状态。 |

插件执行异常或在插件操作中按 Ctrl+C 时，未完成配对的 `rows` 为空，`partial_findings` 单列已经观察到的直接反证。摘要中的 `partial_critical` 不计入已完成的高风险，未完成项不给通过，也不能用于比较或定向复测。请用出错案例的单对命令排查，再新建完整批次。

实验 JSON 采用原子替换，比较时校验内容摘要、重新生成脚本、检查每个观察点并从命中数据重算判定和汇总。**本地 SHA-256 不是签名**，防止意外损坏而非伪造证据；`verify-run` 只用于原有五维评测。重放保证合成输入相同，不保证非确定插件、异步维护或不同外部状态产生同样输出。
