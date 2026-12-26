# 2026-12-22 四臂实跑的运行可靠性加固（1.3.2）

本文对应 [1.3.2 发布前修订](../CHANGELOG.md)。事实来源是正式实验 `758a5bde4ec3a1544b8ed340` 的账本、日志与工作区交付物 `deliverables/valley-fourarm-2026-12-22/POSTMORTEM_AND_NEXT_RUN.md`（复盘不随源码包发布）。本文不重写该次成绩，也不把事后改动说成已在该次运行中生效。

## 1. 已观察到的两个流程问题

- **固定并发数不是内存预算。** 32 GiB 宿主机在正式作答中多次出现宿主提交内存耗尽和 `MemoryError`；`max_parallel` 从 4 调到 2 后暂时恢复，再改到 8 又失败。最后改为 12 才跑完，只能说明当时宿主余量足够，不能说明 12 是安全默认。错误发生在提交请求之后的收尾/归档路径时，还可能留下 `archive_error`，无法把它当作无作答后免费重抽。
- **实验标识没有冻结并发条件。** 模型、插件、提示等进入 experiment id，`max_parallel` / `slots_per_arm` / `slot_shards` 没有。于是同一正式实验内可以混入不同并发阶段的记录；现有报告虽然会标「设计不一致，不下结论」，但拦截发生得太晚，费用和不可比数据已经产生。

## 2. 本版改动

### 2.1 派发前宿主内存准入（`host_memory_guard`）

- 新增无第三方依赖的 `bench/host_resources.py`：Windows 读 `GlobalMemoryStatusEx` 的可用物理内存/页文件可用量，Linux 读 `/proc/meminfo` 的 `MemAvailable` 与 `CommitLimit - Committed_AS`。
- `Gate.wait()` 在排队前及拿到并发许可后各检查一次；低于 `host_commit_free_min_mb`（默认 4096）或 `host_physical_free_min_mb`（默认 1024）就等待，回升后才派发。开启后读数失败或平台不支持同样等待，不把「测不到」当「内存足够」。
- 状态变化写 `<runs>/_gate.jsonl` 的 `memory_pause` / `memory_resume`，并输出提示。只阻止新尝试，不杀在途请求，不改写已有账本，不自动重抽。
- **默认仍关闭**以兼容旧配置和受管环境；`config.example.json` 已开启。建议新正式运行显式开启，并根据宿主实测把并发降到留有余量的水平。

### 2.2 同一实验续跑冻结运行条件

`_execute_slots` 在创建 Gate/代理、发请求之前读取同 experiment id 的既有 attempts/results。若已有记录的 `max_parallel`、本计划臂的 `slots_per_arm` 或 `slot_shards` 与本次不同，直接拒绝并提示恢复原配置，或先备份、将旧 `runs/` 目录改名归档，再用空的新 `runs/` 重新 setup、登记新实验（`stage1` / `stage2` 固定写入包根 `runs/`，没有 `--runs` 选项）。旧记录缺少这些字段视为未知，不伪造冲突；不同 experiment id 的记录不参与。

这项检查保护**新代码的后续运行**。历史账本不被修改；报告端对设计不一致的既有告警继续保留。

## 3. 验证与边界

- `tests/test_valley_hardening.py` 新增 8 项回归：并发漂移、槽数/分片漂移、不同实验与旧记录不误伤、冲突在 Gate 创建前拒绝、低内存等待且不占许可、拿许可后内存下降会归还、默认关闭与开启时读数失败 fail-closed、阈值边界。
- 阈值只是派发时观测，不是操作系统内存预留；已运行的子进程仍可能在判分、序列化或归档时耗尽内存。它不能修复已经发生的 `archive_error` / `crash`，也不能替代足够的物理内存、合理的页文件和保守并发。
- 本版没有修改判分器、评分标准、统计公式、报告中的历史成绩，也没有引入自动重试宿主内存错误。
- 该次实跑还暴露了其他运维/研究限制：正式确认功效有限、部分 token 用量不完整、重抽披露、旧运行时与新版覆盖层兼容性。它们不由这两个运行门禁修复，仍应按复盘逐项处理。
