# 接口与数据格式

`run_session(snapshot, commands)` 接收初始快照 `snapshot` 和操作列表 `commands`，返回 `{"snapshot": final_snapshot, "results": results}`。不得修改实参。返回的 `final_snapshot` 必须可经 JSON 往返后再次传给 `run_session` 继续执行。

所有键为非空 ASCII 字符串，值为整数，标签 `tag` 为非空 ASCII 字符串或 `null`。事务号 `tx_id` 和保存点名为非空 ASCII 字符串。

## 快照与 v1 → v2 迁移
- 旧版 v1 快照：`{"v": 1, "ts": int, "kv": {key: [val, tag]}, "wal": [...]}`。启动时必须先迁移为 v2：把 `kv` 中每个键转为单条版本记录 `versions[key] = [[ts, val, tag]]`，再按 `docs/recovery.md` 回放 `wal`。
- 新版 v2 快照：`{"v": 2, "ts": int, "versions": {key: [[commit_ts, val, tag], ...]}, "wal": [...]}`。每个键的版本列表按 `commit_ts` 严格升序；删除墓碑表示为 `[commit_ts, null, null]`。返回的 `snapshot["versions"]` 按键字典序排列。

## 事务基本操作
- `["begin", tx_id]` / `["begin_ro", tx_id]`：以当前 `ts` 作为快照点 `snap_ts` 开启读写或只读事务。若 `tx_id` 当前仍活跃，返回 `"err:active"`；否则返回 `"ok"`。已提交、已中止或崩溃丢弃的 `tx_id` 之后可复用，但每次开启视为独立事务实例。
- 后续事务操作若 `tx_id` 当前不活跃，返回 `"err:missing"`。
- `["put", tx_id, key, val, tag]`：在事务写缓存中写入 `(val, tag)`；只读事务返回 `"err:readonly"`，其余返回 `"ok"`。
- `["del", tx_id, key]`：在事务写缓存中写入墓碑 `(null, null)`；只读事务返回 `"err:readonly"`，其余返回 `"ok"`。
- `["abort", tx_id]`：丢弃事务写缓存并结束事务，返回 `"aborted"`。
- `["get", tx_id, key]`：若 `key` 在本事务写缓存中，返回 `[val, tag]`（墓碑返回 `null`），不记已提交读依赖；否则读取 `commit_ts <= snap_ts` 的最新已提交版本，记录点读 `key` 与写读依赖（若该版本由本次运行/最近一次重启后的某提交事务写入），返回 `[val, tag]` 或 `null`。
- `["scan_range", tx_id, lo, hi]`：闭区间 `[lo, hi]`（按字符串字典序）。记录范围谓词 `(lo, hi)`。合并本事务写缓存与 `snap_ts` 快照中所有区间内键：未在本事务写缓存中的键，若存在 `commit_ts <= snap_ts` 的最新已提交版本（含墓碑），记录其写入事务的写读依赖。返回所有可见且非墓碑的 `[key, val, tag]`，按 `key` 升序。
- `["scan_tag", tx_id, tag]`：`tag` 为非空字符串。记录标签谓词 `tag`。合并本事务写缓存与 `snap_ts` 快照：
  - 若 `key` 在本事务写缓存中，仅当写缓存中非墓碑且标签等于 `tag` 时返回 `[key, val]`（若本事务改走了某键的 `tag` 或删除了它，必须从结果中隐藏）。
  - 若 `key` 不在写缓存中，取 `commit_ts <= snap_ts` 的最新已提交版本 `cur`：若 `cur` 非墓碑且标签等于 `tag`，则记录 `key` 命中该标签、加入结果、并记录 `cur` 写入者的写读依赖；若 `cur` 的写入者将 `key` 从 `tag` 改为其他标签或删除（即 `cur` 之前紧邻版本非墓碑且标签为 `tag`），也必须记录 `cur` 写入者的写读依赖。
  - 返回按 `key` 升序的 `[[key, val], ...]`。
