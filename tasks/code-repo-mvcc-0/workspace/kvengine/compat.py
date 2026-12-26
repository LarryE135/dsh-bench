import copy


def migrate_snapshot(snapshot):
    snap = copy.deepcopy(snapshot)
    if snap.get("v") == 1:
        ts = snap["ts"]
        versions = {k: [[ts, pair[0], pair[1]]] for k, pair in snap.get("kv", {}).items()}
        return {"v": 2, "ts": ts, "versions": versions, "wal": list(snap.get("wal", []))}
    return snap
