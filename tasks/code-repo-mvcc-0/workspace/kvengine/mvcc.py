class Transaction:
    def __init__(self, nid, tx_id, snap_ts, read_only=False):
        self.nid = nid
        self.tx_id = tx_id
        self.snap_ts = snap_ts
        self.read_only = read_only
        self.write_buf = {}
        self.savepoints = []
        self.read_keys = set()


def latest_committed(versions, key, snap_ts):
    hist = versions.get(key)
    if not hist:
        return None
    for entry in reversed(hist):
        if entry[0] <= snap_ts:
            return entry
    return None


def latest_version(versions, key):
    hist = versions.get(key)
    return hist[-1] if hist else None


def tx_get(tx, versions, key):
    if key in tx.write_buf:
        val, tag = tx.write_buf[key]
        return None if val is None else [val, tag]
    tx.read_keys.add(key)
    entry = latest_committed(versions, key, tx.snap_ts)
    if entry is None or entry[1] is None:
        return None
    return [entry[1], entry[2]]


def tx_scan_range(tx, versions, lo, hi):
    keys = {k for k in versions if lo <= k <= hi} | {k for k in tx.write_buf if lo <= k <= hi}
    out = []
    for k in sorted(keys):
        if k in tx.write_buf:
            val, tag = tx.write_buf[k]
        else:
            entry = latest_committed(versions, k, tx.snap_ts)
            if entry is None:
                continue
            val, tag = entry[1], entry[2]
        if val is not None:
            out.append([k, val, tag])
    return out


def tx_scan_tag(tx, versions, tag):
    # Bug: does not hide keys whose uncommitted write changed tag away from `tag`.
    out = {}
    for k in versions:
        entry = latest_committed(versions, k, tx.snap_ts)
        if entry is not None and entry[1] is not None and entry[2] == tag:
            out[k] = entry[1]
    for k, (val, vtag) in tx.write_buf.items():
        if val is not None and vtag == tag:
            out[k] = val
    return [[k, out[k]] for k in sorted(out)]


def tx_savepoint(tx, name):
    tx.savepoints.append((name, set(tx.write_buf)))


def tx_rollback_to(tx, name):
    # Bug: only drops keys added after savepoint, losing pre-savepoint overwritten values.
    for i in range(len(tx.savepoints) - 1, -1, -1):
        if tx.savepoints[i][0] == name:
            kept = tx.savepoints[i][1]
            tx.write_buf = {k: v for k, v in tx.write_buf.items() if k in kept}
            tx.savepoints = tx.savepoints[: i + 1]
            return True
    return False


def tx_release(tx, name):
    for i in range(len(tx.savepoints) - 1, -1, -1):
        if tx.savepoints[i][0] == name:
            tx.savepoints = tx.savepoints[:i]
            return True
    return False
