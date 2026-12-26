# 集群污染溯源与重放规则
events 目录下为乱序分片事件日志（可能含完全重复行，只计一次）；alerts.csv 为零号告警记录。初始时全部节点（N0–N7）、数据分片（D0–D7）和凭证密钥（K0–K3）均为干净状态。
给定截止日 cutoff：
1. 仅保留 `logged <= cutoff` 的事件，按整数 `seq` 取最大 `rev`，再剔除 `cancel=1` 的事件。
2. 仅保留 `reported_day <= cutoff` 的告警（以及追加指令直接给出的新告警）。
3. 按整数 `seq` 升序重放（包括仅有告警触发的 `seq`）：在同一 `seq` 上，**先**生效所有 `seq_effective == seq` 的告警（`node` 令该节点被污染，`key` 令该密钥泄露），**再**执行该 `seq` 的事件：
   - `write`（节点 src 使用密钥 arg 写入分片 dst）：若密钥 arg 当前处于泄露状态，则节点 src 与分片 dst **同时**变为被污染；否则若节点 src 被污染，则分片 dst 变为被污染。
   - `read`（节点 dst 读取分片 src）：若分片 src 被污染，则节点 dst 变为被污染。
   - `replicate`（节点 src 复制到节点 dst）：若 src 被污染，则 dst 变为被污染。
   - `snapshot`（为分片 src 创建唯一备份快照 arg）：记录快照 arg 属于分片 src、创建于本 `seq`，其**干净标记等于本时刻分片 src 是否干净**。此后分片 src 的污染或清理绝不改变既有快照的干净标记。
   - `restore`（用快照 arg 覆盖恢复分片 dst）：若快照 arg 已存在，分片 dst 的污染状态直接变为 `not snapshot_clean[arg]`（用干净快照恢复会清洗分片，用污染快照恢复会污染分片）。
   - `wipe_node`（重装节点 src）：节点 src 变为干净。
   - `rotate`（轮换密钥 src）：密钥 src 变为未泄露（不影响已被污染的节点/分片）。
   - `compromise`（dst 为 `node` 或 `key`）：将实体 src 置为被污染或已泄露。
重放结束后，对每个处于污染状态的数据分片 d，寻找属于 d 且干净标记为真的所有快照中创建 `seq` 最大者作为 `best_clean_snapshot[d]`（若不存在则为 null）。
