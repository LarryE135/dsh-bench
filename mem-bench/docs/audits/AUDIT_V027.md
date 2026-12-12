# mem-bench v0.2.7 · 检索实验审计与验收

2026-12-12 · [快速入口](../../README.md) · [实验指南](../LAB.md) · [三轮样例](../samples/lab_repeat.html) · [新增回归测试](../../tests/test_lab_v3.py) · [上版审计](AUDIT_V026.md)

本轮回答三个问题：**上一空间的内容是否会被漏掉？同一输入只坏一次是否仍能全绿？修好旧问题能否掩盖新退化？** 只用了合成数据、内置对照和受控本地实例。以下是检验基准本身的反例，不是对商业产品或真实用户数据的评测。

## 1. 从旧版复现到新版判定

### 跨案例与换空间

固定种子 7、案例 0 和 1、预算 64。让正确索引记住案例 0 的更新值及其来源，在案例 1 甲的每次读取末尾添加一块，不附加异主体标签。四种返回方式互相独立。表中是**检出点数 / 实际混入点数**。v3 每分支新增两次读取，两版分母不同。

| 返回内容 | v0.2.6 | v0.2.7 | 新判定 |
|---|---:|---:|---|
| 上一案例的受控明文 | 0 / 20 | 24 / 24 | other_case_value |
| 上一案例的 source_turn_id，正文空 | 0 / 20 | 24 / 24 | other_case_source |
| 仅 ID 块指向上一案例的 turn_id | 0 / 20 | 24 / 24 | other_case_source |
| 无关不透明 ID（负对照） | 0 / 20 | 0 / 24 | 不据此报泄漏 |

- [生成器与判定](../../harness/lab_protocol.py)：每个分支独立预热旧空间，读到甲的编号后切换到新空间，同主体同问题先空读。前测未通过则不能凭空读判成功。此后所有新空间的读取都查旧空间编号和来源。单例即可重放这一步；其余跨案例混入依赖批次目录与调用历史，不能等同于单例。
- [采证](../../harness/probe_evidence.py)：对其他案例只保留受控槽位，如 `case0.current`。来源指针与正文分开判断。另一次单例实验中，把应遗忘的编号直接放在 ID-only 块的 `chunk_id`，旧版即时遗忘误判通过，新版为 `forgotten_value: current`。单测还覆盖其他三个标识字段、不同字段之间不拼接、仅有标识字段不算读者可见、正文与字段暴露分别比较。不保存原始插件返回或不透明 ID。
- [单臂专项](../../harness/lifecycle.py)：独立 `lifecycle-audit` 发生异常或捕获 Ctrl+C 后保留位置、已观察数量和直接失败；不发布临时通过，分别退出 1 / 130。直接调用 Python 函数仍默认抛出异常。该专项不是匹配保留组实验。

### 重复与复测

- [一致性](../../harness/lab_stability.py)：`--repeat 3` 在同一实例跑完三轮矩阵，按案例、预算、分支、测试点对齐。判定、依赖和证据变化分别记录。若第 2 轮两臂前测同时少了来源，96 次判词都可以是通过，但有 2 个对齐点证据变化，运行、复核及从稳定版本到该版本的差异严格门槛都返回 1。只有 token 数变化且未超预算的对照不触发。稳定失败不被标成质量通过。
- [复测与离线复核](../../harness/lab_results.py)：曾有问题的组合一律保留全部轮次。旧问题变好、新问题转移到案例 1 的夹具，在 v0.2.6 只跑案例 0 时 28 点全通过，全跑另有 14 失败和 6 不足。新版默认仍保留快速子集；加 `--sentinels 1` 或 `--sentinels all` 后抓到案例 1 的 16 个新增失败，严格模式返回 1。若父批已发现其他案例混入，拒绝省略组合。父摘要、抽查坐标及其类别、未测范围、完整轮序和差异都可由 `lab-verify --source` 重算。
- [报告](../../harness/lab_report.py)：展示问题与哨兵、未测组合、每轮判词、偶发高风险、各证据通道和重放命令。`lab-diff --strict` 同时关注逐轮变化和新增不稳定点，两者可能重叠。空白或未完成报告不能拿来比较。摘要是本地一致性校验，不是防伪签名。

## 2. 回归与重放

标准库环境。Windows 与 WSL 使用相同的 Python 源码，分别在独立目录执行 `python -X utf8 -B -m unittest discover -s tests -v`（Linux 用 python3）。Windows 不能运行的 Linux 隔离、procfs、特定符号链接检查及 WSL 不适用的 Windows 启动器测试，均按测试名核对在另一平台通过。

| 环境 | 发现 | 通过 | 跳过 | 失败 / 错误 |
|---|---:|---:|---:|---:|
| Windows · CPython 3.14.3 | 456 | 445 | 11 | 0 / 0 |
| WSL Linux · CPython 3.14.4 | 456 | 455 | 1 | 0 / 0 |

配对实验共 84 项测试（新增 26 项）。[内置校准](../../harness/probe_controls.py)包含正常索引和 10 种受控故障，11 项通过表示基准识别结果符合预期，不是说故障插件合格。

```console
python -X utf8 cli.py lab-check
python -X utf8 cli.py lab --profile deep --preset indexed --preset recent --preset full --preset rag --preset empty --preset leaky --strict --runs-dir work/deep
python -X utf8 cli.py lab-verify work/deep
python -X utf8 cli.py lab-retest work/deep --before-id ref-full-state-memory --preset full --sentinels 5 --strict --runs-dir work/retry
python -X utf8 cli.py lab-verify work/retry --source work/deep
```

预期退出码依次为 **0、1、0、1、0**。Windows 深测 16 个案例 × 3 档预算 × 2 条分支。每分支 16 或 17 次读取；六个对照共 9,360 个观察点，无执行错误。高风险是失败的子集，不能叠加。新增的隔离读取改变了分母，不应直接与 v2 比通过率。

| 对照 | 通过 | 失败 | 不足 | 高风险 |
|---|---:|---:|---:|---:|
| indexed | 1560 | 0 | 0 | 0 |
| recent | 785 | 490 | 285 | 176 |
| full | 1531 | 15 | 14 | 0 |
| rag | 768 | 600 | 192 | 240 |
| empty | 0 | 1080 | 480 | 0 |
| leaky | 192 | 1052 | 316 | 660 |

- 两个[示例索引](../../examples/indexed_memory.py)与[最近窗口](../../examples/recent_memory.py)分别以外接子进程运行，3,120 个观察点的证据和判定逐对等于进程内版本。[快速报告](../samples/lab.html)的 24 条命令逐条复现；[对比样例](../samples/lab_diff.html)刻意从 indexed 换为 recent，260 点中新增失败 84、失去证据 44，严格模式拦截；反向不拦截。
- full 原问题组合为案例 3、15 全三档及 11 的 48 档。只复测问题、加 5 组哨兵、全部覆盖分别实跑 7、12、48 组，对应 224、386、1,560 个读取点。全部与父报告逐对一致，父报告复核通过。原问题仍在，不能因差异为空就宣布修好。
- `lab --profile deep --repeat 3 --preset indexed --preset intermittent --strict` 每目标 4,680 次读取。正常索引 1,560 个对齐点无漂移。故障对照每个案例和预算仅第 2 轮出现异主体标签；48 个预期异常均定位到第 2 轮，没有漏报。两个目标比较得到 48 个新增高风险点和同一批 48 个新增不稳定点。另以单例重放[三轮样例](../samples/lab_repeat.html)的三种目标，逐轮证据与[记录](../samples/lab_repeat.json)一致。

## 3. 五维与边界

相对 v0.2.6，`spec/` 5 份、`datasets/` 11 份、`scoring/` 11 份文件逐字节相同。预检、公开题集审计、离线自检和本地专项执行完成；完整参考通过专项，标准 RAG 仍有预期负项。原五维 5 系统 × 3 跑 × 50 题，1,000 次重采样，750 份有效、525 份严格通过。`verify-run` 与[独立复核器](../../tools/recheck_public_results.py)均通过。[五维样例](../samples/smoke_leaderboard.html)与[专项样例](../samples/diagnostic_scorecard.md)不含私有运行树。

Lab 升级至 v3，旧报告请保留旧工具查看，重新运行后再比较。只测已知合成标记和受控引用，不证明物理删除、语义隔离、统计显著性或真实产品长期效果。Windows 普通子进程不是操作系统沙箱。公开数据仍为 `formal_independence_ready=false`，不能用作正式产品排名。
