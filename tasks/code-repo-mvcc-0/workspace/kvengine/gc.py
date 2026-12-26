def compact_versions(versions, min_snap):
    # Bug: drops everything before latest regardless of active snapshots.
    dropped = 0
    for k, hist in versions.items():
        if len(hist) > 1:
            dropped += len(hist) - 1
            versions[k] = [hist[-1]]
    return dropped
