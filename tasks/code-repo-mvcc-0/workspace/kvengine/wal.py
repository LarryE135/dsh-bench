import json


def wal_checksum(lsn, tx_id, commit_ts, writes):
    raw = json.dumps([lsn, tx_id, commit_ts, writes], ensure_ascii=False, separators=(",", ":"))
    return sum((i + 1) * ord(ch) for i, ch in enumerate(raw)) % 1000003


def make_wal_record(lsn, tx_id, commit_ts, write_buf):
    writes = [[k, write_buf[k][0], write_buf[k][1]] for k in sorted(write_buf)]
    return [lsn, tx_id, commit_ts, writes, wal_checksum(lsn, tx_id, commit_ts, writes)]


def replay_wal(state, raw_wal):
    # Bug: skips bad records instead of truncating tail, and blindly re-applies <= ts records.
    valid = []
    ts = state["ts"]
    versions = state["versions"]
    for rec in raw_wal:
        if isinstance(rec, list) and len(rec) == 5 and rec[4] == wal_checksum(rec[0], rec[1], rec[2], rec[3]):
            valid.append(rec)
            for k, val, tag in rec[3]:
                versions.setdefault(k, []).append([rec[2], val, tag])
            ts = max(ts, rec[2])
    state["ts"] = ts
    state["wal"] = valid
    return len(valid) + 1
