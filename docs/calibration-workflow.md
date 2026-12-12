# 流程与校准

这份文档记录「要让结论可信，哪些条件必须先钉死」。全是我们自己踩过的坑，按开跑顺序排列。

## 1 先钉死被测对象

| 项 | 做法 |
|---|---|
| DSH 版本 | `config.dsh_version_pin` 写死；`doctor` 会比对，不一致直接拒绝开跑。新 DSH 版本要先在 `bench/fidelity_allow.yml` 加一节（逐条写理由与复核版本），否则 setup 的保真检查直接失败 |
| 推理档位 | `reasoning_effort` / `reasoning_efforts` 固定档位（会进实验 id）；不填就是 provider 默认档，报告头会写明 |
| 模型版本 | 指定 `model_version_expected` 后，每份正常作答都需有可归属的完整 2xx 响应，且返回的 `resp_model` 与指定版本一致；请求的 `model` 可能只是路由别名 |
| 工具面 | 每臂一个覆盖层，`expect` 逐条断言（规则数 / PTC 开关 / 关键行参数） |
| 预热 | 各臂统一先跑 `smoke`，不要事后丢掉正式遍次 |

**坑 1**：某些 DSH 版本里 `tools.config.mode: ptc` 已经不生效（启动即 `ValidationError`）。判断「是不是 PTC 工具面」只能看 `tool-executor-native / tool-executor-ptc` 的 `disabled`。

**坑 2**：覆盖层写错一行 id，DSH 会静默忽略（甚至整层不生效），两臂跑出来一模一样还不报错。所以每次建会话前都要读回合成配置做金丝雀断言。

**坑 3**：预设的差异一半在参数上（压缩阈值、结果裁剪、搜索抽样），只对齐「规则文本」是不够的——那会得到「规则一致、参数不一致」的假对照。

## 2 记账：不要相信面板

- 每个臂单独一个记账代理端口（`arms.<臂>.proxy_port`），代理逐次记录 `cache_hit / cache_miss / output` 与耗时。
- 用运行期生成的 route 覆盖层把模型 `baseURL` 指过去；命令行覆盖层优先级高于网页保存的地址，因此不会串。
- 费用一律**按 token 重算**，不取面板里的金额；面板金额受时段折扣与缓存口径影响，跨臂不可比。
- 半价时段：若某臂恰好跑在折扣时段，钱会凭空少一半。统一按高峰价折算即可消除。

## 3 并发与槽

- 同一启用臂的两个阶段不能复用遍号。例如 `[0, 5)` 和 `[5, 8)` 合法；后一阶段从 4 开始会在探测上游前被拒绝。不同臂可用相同遍号。
- `max_parallel` 是**全局**上限；`stages.*.slots_per_arm` 是每臂的并行槽。
- 槽多不等于快：同机多槽会抢磁盘和网络，**工具耗时会被放大**（实测同一臂并发翻三倍后，单次工具耗时接近翻倍）。报告墙钟必须说明并发量级，否则两臂不可比。
- `slot_shards` 把每臂的槽再分片，避免一个臂同时打开过多文件句柄。
- 主终点是配对正确率差。费用和墙钟作辅证；缓存命中也会随并发和时段改变。

## 4 供应商抗故障

- `provider_retry`：503/429 时运行内重试（30/90/180 秒退避，每次换干净工作目录），避免一次抖动毁掉整个 run。
- `provider_health_probes` / `provider_probe_s`：开跑前连续探测通过才放行。
- `provider_fail_threshold` + `adaptive_slots`：连续失败即熔断暂停；最近 10 分钟错误率过高时自动把并发减半。
- 事故恢复：供应商故障直接续跑即可，不必主动清理。清理 `provider_error` 不算重抽；移除有效作答再跑会留下重抽标记。`retry --status exit1` 仅匹配退出码 1，不匹配 `exit12` 或 `exit-9`。`timeout` / `exitN` 是有效失败样本，不要拿 `retry` 重抽；确认是环境故障（例如 DSH 启动即崩）才用 `retry --status provider_error,exit1 --i-know-this-biases`，重抽的记录带 `resampled`。
- 各臂有效失败样本比例相差超过 `failure_rate_warn_pp`（默认 10 个百分点）时阶段对账会提示，先查原因再下结论。

## 5 判分与重跑

- `grading: after`：全部跑完再判。归档缺失先恢复 `_logs/<rid>/work`，再 `grade` 补评。补评和重新作答不同，不应因判分故障重复付费。
- `grading: inline`：判分报错时即使设置 `keep_workdirs: delete` 也会归档答卷。先排查 `detail.grader_error`，修复环境后用 `grade`，不要用 `retry`。
- `grade --regrade --prefix <前缀>`：只重评某类题，旧结果自动备份。缺失归档会报告 `work_missing`，恢复后用普通 `grade`。如果仅剩 `work_missing` 且没有原始作答状态，须先从备份恢复作答记录，不能假设原来是正常退出。
- `forget <前缀>`：题面或判分标准发现有错时把该批作废（不删数据，只标无效）。
- 判分器改动后先跑 `selftest`，再 `grade --regrade`。
- 慢机 / 高负载机器：`python bench/grade.py --calibrate` 测本机系数，填 `grade_time_scale`（或 `DSHB_GRADE_TIME_SCALE`）；系数≠1 会写进 grading_id，报告把它当作不同评分标准。

## 6 开跑前 checklist

```
[ ] doctor 全绿：python 依赖、dsh 可执行、版本 pin、端口空闲、磁盘 >= 20 GB
[ ] config 里只有预先计划的基准臂和各候选臂，端口不冲突；expect 断言写得能被打回（故意改错一层试试）
[ ] setup 建好 profile，runs/_setup/profiles.json 每臂一个中性名字；runs/_setup/verified_<实验id>.json 已生成（docker 模式没有，开跑加 --unverified）
[ ] smoke 两题跑通，代理日志里能看到 token 记账
[ ] leakcheck 通过（题目目录里没有答案明文、没有题源字样）
[ ] 记录开跑环境：DSH 版本、模型版本、并发、时段
[ ] 预先固定题单、候选臂、margin 与最终遍数；interim 只排查异常，不作为停止规则
```

## 7 报告口径

- 主表核对题数、簇数、缺题方向、记账配对题数和实际判定水平。两个候选臂时，整组 95% 对应每比较 97.5%。
- `--unverified`、`resampled`、待评、评分故障等均需查明原因。旧快照没有质量字段不等于零次重抽。
- 主报告逐臂配对，评分卡取所有有成绩臂的交集。无全臂共同题时查阅逐臂表，不沿用旧评分卡。
- 相对量：费用比（含区间）与正确率差（含区间）必须成对出现，单看一边会误导。
- 墙钟：只在同一并发量级下横比，并注明是否排除排队等待。
