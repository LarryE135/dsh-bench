# WAL、崩溃恢复与安全垃圾回收

## WAL 记录与校验
每条 WAL 记录格式为 `[lsn, tx_id, commit_ts, writes, checksum]`：
- `lsn` 从 1 起连续递增；`commit_ts` 为正整数；
- `writes` 为按 `key` 升序排列的 `[[key, val, tag], ...]`（删除为 `[key, null, null]`）；
- `checksum` 计算公式：将 `[lsn, tx_id, commit_ts, writes]` 序列化为无空格 JSON（`json.dumps(..., ensure_ascii=False, separators=(",", ":"))`），取 `sum((i + 1) * ord(ch) for i, ch in enumerate(raw)) % 1000003`。

## 启动回放与 `crash_reopen`
从下标 0 开始按 `expected_lsn = 1, 2, ...` 顺序扫描 WAL：
- 若某条记录结构非法、`lsn != expected_lsn`、`commit_ts < 1`、`writes` 格式非法或 `checksum` 不匹配，**立刻停止回放并截断该条及之后的全部尾部记录**（模拟崩溃残尾丢弃）。
- 合法记录保留在 WAL 中：若 `commit_ts <= 当前 ts`，视为已落盘（幂等跳过，不重复追加到 `versions`）；若 `commit_ts > 当前 ts`，把 `writes` 追加到 `versions` 并将 `ts` 推进到 `commit_ts`。

操作 `["crash_reopen", extra_wal]`：
- 丢弃全部尚未提交的活跃事务并清空内存中的串行化图（崩溃后无活跃旧事务）；
- 将 `extra_wal` 追加到当前有效 WAL 尾部，再执行完整的 WAL 回放与残尾截断；
- 返回 `"reopened:<ts>"`。

## 安全压缩与 GC（`["compact"]`）
令 `min_snap` 为所有当前活跃事务的 `snap_ts` 与当前 `ts` 的最小值。
- **版本压缩**：对每个键，保留 `commit_ts <= min_snap` 的最新一条版本（即使它是墓碑，也不删除键本身）以及所有 `commit_ts > min_snap` 的版本；丢弃更早的旧版本。返回 `{"dropped_versions": 丢弃的版本总数}`。
- **串行化图清理**：仅可清理**绝不可能**参与未来任意环的已提交节点。注意：即使某已提交事务 `C` 满足 `C.commit_ts <= min_snap`，只要存在某已提交事务 `X` 满足 `X.commit_ts > min_snap` 且在串行化图中有路径 `X -> ... -> C`，`C` 仍可能参与未来环，不得提前清理！但当 `compact` 运行后，也应及时回收真正不可达的历史节点，避免在数千笔连续事务的负载下退化超时。
