# 流程与校准

新一批应用挑战见 [agent-v7 运行与复核](agent-v7.md)。此前的挑战套件见 [agent-v6](agent-v6.md)、 [agent-v5](agent-v5.md)、[agent-v4](agent-v4.md)、[agent-v3](agent-challenge.md) 和 [agent-pilot 与 agent-hard](agent-hard.md)。这条路线在 `runs_pre` 用基准臂诊断，`pilot-report` 不改题目角色。正式阶段另用 `runs`，沿用预先固定的题单和停止点。

## 首次真实测试：按步骤决定是否继续

以下命令从项目根目录执行。Windows 可用 `python -X utf8` 或 `.\run.bat`，WSL 可用 `python3` 或 `./run.sh`。示例中的 `python` 指已装好依赖的解释器。每一步先看退出码和警告，不要把整页当作一条脚本执行。用独立配置时把 `--config 路径` 放在每个子命令前，不能省略。

1. **隔离环境。** 用独立账号或虚拟机和干净副本。默认 `env` 使用断网变量，不是操作系统沙箱；默认权限是 `danger-full-access`。为每个实验指定包外、中性且不同的 `dsh_home`、`work_root`、`state_root`，不要从 Windows 和 WSL 共用一个运行目录。宿主 `setup` 会尝试把原 DSH_HOME 中已有的凭据文件复制到评测专用目录；建议使用仅供测试、有限额的独立凭据，不要分享这些目录。自行检查磁盘、单题时间预算、上游地址和真实价表。需要无模型预演时先运行 `python bench/mock/rehearse.py --tasks 44 --three-arm`（默认跨 30 题/10 簇门槛，覆盖正式「是」判定）；`--tasks 10 --three-arm` 是小样本快速回归，只断言「样本不足，不下结论」。
2. **检查配置。** 首次 `python bench/bench.py doctor` 可生成 `config.json`，修改后重新体检。先确定对照臂、模型、版本、价表、非劣界、题单、并发和停止点。再执行 `python bench/bench.py setup`。这一步可能联网安装插件和 JS 工具；宿主机的模型启动检查只使用本机回环服务。确认发出了当前实验的通行证。如果 JS 依赖未就绪，含新增 JS 作答的批次会在访问上游前停止；检查 Node 及 `DSHB_NODEKIT` 中的 Jest。
3. **看预算。** `python bench/bench.py smoke --plan` 不探测上游、不作答、不评分。默认两臂各两题为 4 份，三臂为 6 份。预览不保证上游可用。`smoke`、`pre`、`stage1`、`stage2` 都支持 `--plan` 和 `--max-new N`：若缺口大于 N 则整批拒绝；N=0 只能复用或补评。它不是“只跑前 N 份”，也不限制模型请求数、重试或金额。健康探测不在作答用量里，仍可能收费；请另设供应商侧硬额度。`--no-gate` 不会关闭真实作答。
4. **第一次可能产生模型费用。** 默认双臂只执行 `python bench/bench.py smoke --max-new 4`。逐臂确认交付文件、正确的服务端模型、工具和非零用量。全错警告不改变链路退出码，但应暂停排查，不能自动扩跑。若随后固定 `model_version_expected` 导致实验 ID 改变，请重新设置、预览和冒烟。
5. **决定正式规模。** `python bench/bench.py stage1 --suite v2-core --plan` 默认共 980 份（98 题 × 双臂 × 5 遍）。可先按下面的单题命令验证一题 × 双臂 × 5 遍。它仍是正式计划的一部分，不允许看分后挑题、重抽或更改停止点。

```text
python bench/bench.py stage1 --suite v2-core --only know-mmlupro-10359 --plan
```

只有在该题缺口和费用都已核准后，才把末尾的 `--plan` 换成 `--max-new 10`。该题做完后，去掉 `--only` 和题号再次预览，默认还差 970 份。核准剩余量后用相同套件执行，按预定终点完成所有阶段，最后运行 `python bench/bench.py report --suite v2-core`。退出码 0 表示生成了报告，不代表通过非劣效检验。

**选题路线不要混用。** 固定 `--suite v2-core` 无需预跑校准。`quick` 默认 24 题 × 两臂 × 5 遍 = 240 份，仅适合诊断，请另开副本。若确实要校准，在独立副本先 `pre --plan`（默认 155 题 × 基准臂 × 2 遍 = 310 份），再带核准上限预跑、评分。用 `calibrate --dry` 检查日志，不带 `--dry` 会写入题目角色和清单。校准后用不带 `--suite` 的 `stage1 --plan` 核对主测题，报告同样省略 `--suite`。不要在正式作答后再选题。

**复核旧计划。** 用 `report --suite v1-core` 查看原 103 题的记录。5 道判分隔离不足的 Polyglot 题仅供诊断。旧预跑账本中这些题的记录会在校准时列明并排除，无需补跑。旧正式账本仍按原计划核对，不能改用 98 题清单追认结论。新实验请用独立副本。

## 1 先钉死被测对象

| 项 | 做法 |
|---|---|
| DSH 版本 | `config.dsh_version_pin` 写死；`doctor` 会比对，不一致直接拒绝开跑。新 DSH 版本要先在 `bench/fidelity_allow.yml` 加一节（逐条写理由 `reason` 与复核版本上限 `until`，两者必填且 `until` 为合法版本号；过期或缺失时 setup 的保真检查 fail-closed），否则直接失败 |
| 推理档位 | `reasoning_effort` / `reasoning_efforts` 固定档位（会进实验 id）；不填就是 provider 默认档，报告头会写明 |
| 模型版本 | 指定 `model_version_expected` 后，每份正常作答都需有可归属的完整 2xx 响应，且返回的 `resp_model` 与指定版本一致；请求的 `model` 可能只是路由别名 |
| 题单与终点 | 配置 `final_stage`：默认 `stage1` 为 5 遍；若预定 8 遍，在首次正式作答前设为 `stage2`，按同一题单完成两阶段。不允许看期中分数再决定是否追加。 |
| 工具面 | 每臂一个覆盖层，`expect` 逐条断言（规则数 / PTC 开关 / 关键行参数） |
| 预热 | 各臂统一先跑 `smoke`，不要事后丢掉正式遍次 |

**坑 1**：某些 DSH 版本里 `tools.config.mode: ptc` 已经不生效（启动即 `ValidationError`）。判断「是不是 PTC 工具面」只能看 `tool-executor-native / tool-executor-ptc` 的 `disabled`。

**坑 2**：覆盖层写错一行 id，DSH 会静默忽略（甚至整层不生效），两臂跑出来一模一样还不报错。所以由 setup 读回合成配置逐臂断言，再用冒烟核对实际调用的工具。

**坑 3**：预设的差异一半在参数上（压缩阈值、结果裁剪、搜索抽样），只对齐「规则文本」是不够的——那会得到「规则一致、参数不一致」的假对照。

## 2 记账：不要相信面板

- 每个运行槽独占一个代理，首槽优先用 `arms.<臂>.proxy_port`。每份作答启动前先确认代理登记了本次 `rid`。代理按请求记录用量、模型与耗时。
- 用运行期生成的 route 覆盖层把模型 `baseURL` 指过去；仍要检查 `usage_*.jsonl` 是否有对应的 `tag`、完整响应和正确模型。
- 费用一律**按 token 重算**，不取面板里的金额；面板金额受时段折扣与缓存口径影响，跨臂不可比。
- 半价时段：若某臂恰好跑在折扣时段，钱会凭空少一半。统一按高峰价折算即可消除。

## 3 并发与槽

- 同一启用臂的两个阶段不能复用遍号。例如 `[0, 5)` 和 `[5, 8)` 合法；后一阶段从 4 开始会在探测上游前被拒绝。不同臂可用相同遍号。
- `max_parallel` 是**全局**上限；`stages.*.slots_per_arm` 是每臂的重复组数上限，实际槽数还取决于分片。
- 槽多不等于快：同机多槽会抢磁盘和网络，**工具耗时会被放大**（实测同一臂并发翻三倍后，单次工具耗时接近翻倍）。报告墙钟必须说明并发量级，否则两臂不可比。
- `slot_shards` 将每个重复组按题号列表切成不重叠的分片，可能增加槽数、端口和文件句柄需求；`max_parallel` 限制同时执行的作答。
- 主终点是配对正确率差。费用和墙钟作辅证；缓存命中也会随并发和时段改变。

## 4 供应商抗故障

- `provider_retry`：对识别为供应商故障的请求运行内重试（退避基数 30/90/180 秒并加随机抖动，每次换干净工作目录），避免一次抖动毁掉整个 run。
- `provider_health_probes` / `provider_probe_s`：开跑前连续探测通过才放行。
- `provider_fail_threshold` + `adaptive_slots`：连续失败即熔断暂停；最近 10 分钟错误率过高时自动把并发减半。
- 事故恢复：供应商故障直接续跑即可，不必主动清理。清理 `provider_error` 不算重抽；移除有效作答再跑会留下重抽标记。`retry --status exit1` 仅匹配退出码 1，不匹配 `exit12` 或 `exit-9`。`timeout` / `exitN` 是有效失败样本，不要拿 `retry` 重抽；确认是环境故障（例如 DSH 启动即崩）才用 `retry --status provider_error,exit1 --i-know-this-biases`，重抽的记录带 `resampled`。
- 各臂有效失败样本比例相差超过 `failure_rate_warn_pp`（默认 10 个百分点）时阶段对账会提示，先查原因再下结论。

## 5 判分与重跑

- 选用 `grading: manual` 时，`smoke` 核对作答状态、模型、用量与工具记录。它会显示待评分或结构检查结果，正式评分由操作者运行 `grade`。结构通过只说明提交格式合格。
- `grading: after`：本次作答完成且对账通过后自动统一评分。归档缺失先恢复 `_logs/<rid>/work`，再 `grade` 补评。补评和重新作答不同，不应因判分故障重复付费。
- `grading: inline`：判分报错时即使设置 `keep_workdirs: delete` 也会归档答卷。先排查 `detail.grader_error`，修复环境后用 `grade`，不要用 `retry`。
- `grade --regrade --prefix <前缀>`：只重评某类题，旧结果自动备份。缺失归档会报告 `work_missing`，恢复后用普通 `grade`。如果仅剩 `work_missing` 且没有原始作答状态，须先从备份恢复作答记录，不能假设原来是正常退出。
- `forget <前缀>` 会立即把匹配的作答和评分移至 `_forgotten.jsonl`，可能影响同一目录内的多个实验。指定 `--batch` 或使用外部题库时，程序还会核对当前题目的指纹。先备份，勿用它清理低分样本。
- 同一答卷的原始状态决定能否重抽。仅移走 `work_missing` 无法补回原答卷，请先恢复归档并补评。核实环境事故后，按原始状态执行的 `retry` 会一起移走关联评分，同一答卷只记一次重抽。状态不明的 `crash` 需要先核查。
- 判分器改动后先跑 `selftest`，再 `grade --regrade`。若仅 `results_*.jsonl` 含损坏行，显式重评会警告、保留坏行并在改写前备份旧结果，可抢救其余可读记录。它不会修复坏行；普通评分、付费续跑与正式报告仍拒绝损坏账本，其他账本损坏或登记缺失终态也不允许强制重评。
- 慢机 / 高负载机器：`python bench/grade.py --calibrate` 测本机系数，填 `grade_time_scale`（或 `DSHB_GRADE_TIME_SCALE`）；系数≠1 会写进 grading_id，报告把它当作不同评分标准。

### 发生中断或异常时

1. 停止派发，保留原目录、运行时配置和题库。等进程退出后执行 `python bench/integrity.py --runs runs`（冒烟为 `runs_smoke`、预跑为 `runs_pre`）。不要靠删除锁文件解决占用。备份整个目录并核对后才考虑 `--fix`：它将损坏行追加到 `.bad` 后原子替换账本，不能还原缺失答案、请求或终态。
   如果修复留下 `_repair_pending.json`，续跑和正式报告会暂停。逐项核查清单、`.bad`、备份和原始日志，恢复缺失证据。只有全部核实后才运行 `python bench/integrity.py --runs runs --confirm-repair`。该命令会归档整份清单。无法核实时保留现场，另用独立目录开始新实验。
2. `interrupted` 或明确的 `provider_error` 不占有效答卷。使用原命令的 `--plan` 查看缺口及已有样本对正式结论的限制，然后按核准上限续跑。即使没形成有效样本，前次请求也可能已计费。`timeout`、`exitN` 算已答错。评分问题用 `grade` 补评，不要为了补评分而重新作答。
3. `archive_error`、登记无终态、同一格的作答与故障时间冲突：先核对 `_map.jsonl`、`_logs/<rid>/work`、原工作目录、请求和备份。不要伪造终态、删账或手填通过标志。确认只是较早的供应商故障时间倒序时，先用 `retry --dry-run` 看影响范围，再决定是否移出这些故障记录。无法核实的运行请保留现场，另开独立副本，不把它当作有效的正式对照。
4. 新一轮 `setup` 更新共享批次后，即使中途失败也不能复用旧通行证。先前版本缺少正式计划、验证或重抽记录时，可以统一重评和描述，不能通过修改配置或快照追认有效。

## 6 开跑前 checklist

```
[ ] doctor 无阻断项：Python 依赖、dsh 可执行、版本 pin、端口；另行检查磁盘、JS 依赖和供应商额度
[ ] config 里只有预先计划的基准臂和各候选臂，端口不冲突；expect 断言写得能被打回（故意改错一层试试）
[ ] setup 建好 profile，runs/_setup/profiles.json 每臂一个中性名字；runs/_setup/verified_<实验id>.json 已生成（Docker 带 preset 时不发证；--unverified 仅用于诊断）
[ ] smoke 两题跑通，代理日志里能看到 token 记账
[ ] leakcheck 通过（题目目录里没有答案明文、没有题源字样）
[ ] 记录开跑环境：DSH 版本、模型版本、并发、时段
[ ] 预先固定题单、候选臂、margin 与最终遍数；interim 只排查异常，不作为停止规则
```

## 7 报告口径

- 主表核对题数、簇数、缺题方向、记账配对题数、`design_issues` 和实际判定水平。两个候选臂时，整组 95% 对应每比较 97.5%。
- `--unverified`、`resampled`、待评、评分故障等均需查明原因。旧快照没有质量字段不等于零次重抽。
- 主报告逐臂配对，评分卡取所有有成绩臂的交集。无全臂共同题时查阅逐臂表，不沿用旧评分卡。
- 相对量：费用比（含区间）与正确率差（含区间）必须成对出现，单看一边会误导。
- 墙钟：只在同一并发量级下横比，并注明是否排除排队等待。
