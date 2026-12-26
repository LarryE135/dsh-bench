"""Capture two independent CLI turns as one answer. Neither turn sees the scoring directory."""
import hashlib
import json
from pathlib import Path
import shutil
import time

import grade
import isolation


def snapshot(work, name="draft.json"):
    """Read once. Reject aliases, duplicate keys, non-integral numbers and partial objects."""
    if isolation.is_link_like(work):
        return None, None
    raw, _ = grade._deliverable_bytes(work, name, limit=1 << 20)
    if raw is None:
        return None, None
    digest = hashlib.sha256(raw).hexdigest()

    def unique(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError("duplicate key")
        return result

    def invalid(_):
        raise ValueError("integer required")

    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique,
                         parse_float=invalid, parse_constant=invalid)
        # Validate Unicode (including escaped surrogates) and bound the combined file.
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        if type(obj) is not dict or len(data) > 1500000:
            return None, digest
    except (ValueError, RecursionError):
        return None, digest
    return obj, digest


def collect(work, first, revised):
    """Use the original memory snapshot, never a draft reconstructed on the second turn."""
    draft, digest = first
    kept = digest is not None and digest == snapshot(work)[1]
    change, final_sha = snapshot(work, "result.json") if revised else (None, None)
    answer = {"draft": draft if kept else None, "revision": change}
    info = {"draft_sha256": digest, "retained": kept, "revision_sha256": final_sha,
            "draft_valid": draft is not None, "revision_valid": change is not None}
    return answer, info


def write_answer(folder, answer):
    # folder belongs to the runner. A candidate-provided delivery.json has no effect.
    root = Path(folder)
    root.mkdir(exist_ok=False)
    with (root / "delivery.json").open("x", encoding="utf-8") as out:
        json.dump(answer, out, ensure_ascii=False, separators=(",", ":"))


def run_pair(invoke, cmd, work, budget, events, errors, followup, stop):
    """CLI launch callback gets (argv, deadline remaining, stdout, stderr)."""
    start = time.monotonic()
    status = invoke(cmd, budget, events, errors)
    first = snapshot(work)
    elapsed = time.monotonic() - start
    phases = [{"status": status, "seconds": round(elapsed, 3)}]
    if status == "ok":
        if stop is not None and stop.is_set():
            status = "interrupted"
        elif elapsed >= budget:
            status = "timeout"
        else:
            # Both docker and local launchers put the --json prompt in the last argument.
            assert cmd[-2] == "--json"
            extra = [str(p) + ".revision" for p in (events, errors)]
            t0 = time.monotonic()
            status = invoke([*cmd[:-1], followup], budget - elapsed, *extra)
            phases.append({"status": status, "seconds": round(time.monotonic() - t0, 3)})
            for src, dst in zip(extra, (events, errors)):
                with open(src, "rb") as incoming, open(dst, "ab") as combined:
                    combined.write(b"\n")
                    shutil.copyfileobj(incoming, combined)
    answer, info = collect(work, first, len(phases) == 2)
    return status, answer, dict(info, phases=phases)
