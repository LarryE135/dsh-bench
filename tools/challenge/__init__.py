"""Deterministic offline inputs for the twelve file-based agent_v3 problems."""

import csv
import io
import json


def compact(obj):
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        + "\n"
    )


def table(header, rows):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(header.split())
    writer.writerows(rows)
    return "\ufeff" + buf.getvalue()


def shards(rng, folder, header, rows, n=9):
    rows = list(rows)
    rng.shuffle(rows)
    return {f"{folder}/part-{i:02}.csv": table(header, rows[i::n]) for i in range(n)}
