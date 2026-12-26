from .compat import migrate_snapshot
from .gc import compact_versions
from .mvcc import (
    Transaction,
    latest_version,
    tx_get,
    tx_release,
    tx_rollback_to,
    tx_savepoint,
    tx_scan_range,
    tx_scan_tag,
)
from .ssi import SSIGraph
from .wal import make_wal_record, replay_wal


def run_session(snapshot, commands):
    state = migrate_snapshot(snapshot)
    next_lsn = replay_wal(state, state["wal"])
    active = {}
    ssi = SSIGraph()
    next_nid = 1
    results = []

    for cmd in commands:
        kind = cmd[0]
        if kind in ("begin", "begin_ro"):
            tx_id = cmd[1]
            if tx_id in active:
                results.append("err:active")
            else:
                active[tx_id] = Transaction(next_nid, tx_id, state["ts"], read_only=(kind == "begin_ro"))
                next_nid += 1
                results.append("ok")
        elif kind == "compact":
            dropped = compact_versions(state["versions"], state["ts"])
            results.append({"dropped_versions": dropped})
        elif kind == "crash_reopen":
            active.clear()
            ssi.clear()
            next_lsn = replay_wal(state, state["wal"] + list(cmd[1]))
            results.append(f"reopened:{state['ts']}")
        else:
            tx_id = cmd[1]
            tx = active.get(tx_id)
            if tx is None:
                results.append("err:missing")
                continue
            if kind == "get":
                results.append(tx_get(tx, state["versions"], cmd[2]))
            elif kind == "put":
                if tx.read_only:
                    results.append("err:readonly")
                else:
                    tx.write_buf[cmd[2]] = (cmd[3], cmd[4])
                    results.append("ok")
            elif kind == "del":
                if tx.read_only:
                    results.append("err:readonly")
                else:
                    tx.write_buf[cmd[2]] = (None, None)
                    results.append("ok")
            elif kind == "scan_range":
                results.append(tx_scan_range(tx, state["versions"], cmd[2], cmd[3]))
            elif kind == "scan_tag":
                results.append(tx_scan_tag(tx, state["versions"], cmd[2]))
            elif kind == "savepoint":
                tx_savepoint(tx, cmd[2])
                results.append("ok")
            elif kind == "rollback_to":
                results.append("ok" if tx_rollback_to(tx, cmd[2]) else "err:savepoint")
            elif kind == "release":
                results.append("ok" if tx_release(tx, cmd[2]) else "err:savepoint")
            elif kind == "abort":
                active.pop(tx_id)
                results.append("aborted")
            elif kind == "commit":
                if not tx.write_buf:
                    active.pop(tx_id)
                    results.append("committed:ro")
                    continue
                if any((last := latest_version(state["versions"], k)) and last[0] > tx.snap_ts for k in tx.write_buf):
                    active.pop(tx_id)
                    results.append("conflict:ww")
                    continue
                new_ts = state["ts"] + 1
                for k in sorted(tx.write_buf):
                    val, tag = tx.write_buf[k]
                    state["versions"].setdefault(k, []).append([new_ts, val, tag])
                state["ts"] = new_ts
                state["wal"].append(make_wal_record(next_lsn, tx_id, new_ts, tx.write_buf))
                next_lsn += 1
                active.pop(tx_id)
                results.append(f"committed:{new_ts}")

    return {"snapshot": state, "results": results}
