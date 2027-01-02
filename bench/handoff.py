"""Collect declared project sources and seal two-turn answers outside the scoring directory."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

import isolation

MAX_FILE = 16 << 20
REVISION_EVENT = {"type": "dsh-bench/revision"}


class InvalidDelivery(ValueError):
    """An answer has the wrong file type or size in an otherwise valid archive."""


def project_files(task):
    """Only Python modules at the root or in one package can be handed in."""
    names = task.get("submission_files")
    if not (isinstance(names, list) and names and all(
            isinstance(n, str) and re.fullmatch(r"(?:[A-Za-z_]\w*/)?[A-Za-z_]\w*\.py", n, re.ASCII)
            for n in names) and len({n.lower() for n in names}) == len(names)):
        raise ValueError("工程交付文件清单无效")
    return tuple(names)


def read_project(work, task):
    """Both graders receive the whole declared project or an empty submission."""
    work = Path(work)
    if isolation.is_link_like(work):
        raise ValueError("交付目录无效")
    names = project_files(task)
    sources = {}
    for name in names:
        path = work / name
        if path.parent != work:
            try:
                st = path.parent.lstat()
            except FileNotFoundError:
                continue
            if isolation.is_link_like(path.parent, st):
                raise ValueError("交付目录无效")
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                raise InvalidDelivery(f"{path.parent.name} 应为目录")
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError("交付目录无效")
        data = read_file(path.parent, path.name, MAX_FILE)
        if data is not None:
            sources[name] = data
    return sources if len(sources) == len(names) else {}


def read_file(work, name, limit):
    """Read one top-level file without following links or opening devices."""
    if name in ("", ".", "..") or any(c in name for c in "/\\:") or isolation.is_link_like(work):
        raise ValueError("交付路径无效")
    path = Path(work) / name
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if isolation.is_link_like(path, st):
        raise ValueError("交付物不能是链接")
    if stat.S_ISDIR(st.st_mode):
        raise InvalidDelivery(f"{name} 应为文件")
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError("交付物必须是单独的普通文件")
    if st.st_size > limit:
        raise InvalidDelivery(f"{name} 交付物过大")
    with open(path, "rb", opener=lambda p, f: os.open(p, f | getattr(os, "O_NOFOLLOW", 0)
                                                      | getattr(os, "O_NONBLOCK", 0))) as f:
        current = os.fstat(f.fileno())
        if not os.path.samestat(st, current) or current.st_nlink != 1:
            raise ValueError("交付物已替换")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise InvalidDelivery(f"{name} 交付物过大")
    return data


def snapshot(work, name="draft.json"):
    """Read once. Reject aliases, duplicate keys, non-integral numbers and partial objects."""
    try:
        raw = read_file(work, name, limit=1 << 20)
    except (OSError, ValueError):
        return None, None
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
                    if dst == events:
                        # Preserve the process boundary even when only the combined log is archived.
                        combined.write(json.dumps(REVISION_EVENT).encode() + b"\n")
                    shutil.copyfileobj(incoming, combined)
    answer, info = collect(work, first, len(phases) == 2)
    return status, answer, dict(info, phases=phases)
