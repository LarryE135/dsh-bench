#!/usr/bin/env python3
"""事件级解析器（v1.3）：从 DSH `--json` 事件流与会话日志提取工具级耗时、裁切返工与真实压缩归因。

兼容三种输入：
  1. `events.jsonl`（`dsh --json` 标准输出，以及 mock `fake_dsh.py` 输出）；
  2. `session/**/*.jsonl`（未压缩 JSONL 会话）；
  3. `session/**/*.jsonl.zstd`（DSH v4 多帧追加 zstd 会话，由 `compression.zstd` 或 `zstandard` 读取）。

保持与 v1.1/v1.2 `events_summary` 完全向后兼容（`final` / `status_events` / `ev_*` 字段不变），
同时新增：
  - `tool_stats`: {tool_name: {"calls", "dur_ms", "errors", "pruned"}}
  - `pruned_count` / `pruned_chars` / `pruned_tokens`
  - `reread_after_prune`: 裁切发生后短窗口内立即重读同一文件或落盘文件的返工次数
  - `compaction_events` / `compaction_dur_s`: 会话事件里的真实压缩次数与墙钟耗时
  - `llm_retries`: 模型重试/流超时重试次数
"""
import datetime
from itertools import groupby
import json
import os
import re
import sys

import handoff
import leakcheck

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

# DSH tool-result-pruner 原始与落盘补丁 marker（详见 dsh-flash-presets/docs/技术文档-省token四机制.md）
PRUNE_MARKER_RX = re.compile(
    r"\[\s*\.\.\.\s*([\d,]+)\s*chars?\s*pruned(?:[^\]]*?(?:full\s+output|saved\s+to)\s*:\s*([^\s\]]+))?[^\]]*\]",
    re.I,
)
PRUNE_FALLBACK_RX = re.compile(
    r"(?:已裁切|已剪枝|pruned)\s*[:：]?\s*([\d,]+)\s*(?:字符|chars?)",
    re.I,
)
# 从 shell/read/grep 参数里抽取文件路径候选，要求扩展名以字母开头避免把 0.25 / 127.0.0.1 / v1.3 误判为文件
PATH_TOKEN_RX = re.compile(r"['\"]?((?:[A-Za-z]:[/\\])?[A-Za-z0-9_./\\-]+\.[A-Za-z][A-Za-z0-9]{0,9})['\"]?")
SPILL_PATH_RX = re.compile(r"spill[/\\]pruned[/\\][^\s'\"]+", re.I)
ISO_FRAC_RX = re.compile(r"(\d{2}:\d{2}:\d{2})\.(\d+)(.*)")
KNOWN_FILE_EXTS = {
    "py", "js", "mjs", "cjs", "ts", "tsx", "jsx", "json", "jsonl", "csv", "tsv", "txt", "md",
    "log", "yml", "yaml", "toml", "ini", "cfg", "conf", "xml", "html", "htm", "css", "sql",
    "sh", "bash", "ps1", "bat", "cmd", "c", "cc", "cpp", "h", "hpp", "rs", "go", "java", "kt",
    "rb", "php", "xlsx", "xls", "docx", "pptx", "pdf", "out", "err", "diff", "patch", "lock",
}

# 审计 S-03：只有「读取型」调用才算裁切后返工。
# 读取类工具：调用本身就是读；shell 类工具：只有命令（按 && ; | 拆段）首词是读取命令时才算；
# run_code：代码里出现读文件的写法才算。运行 / 测试同一个文件（python x.py、pytest）不是返工。
READ_TOOLS = {
    "read", "read_file", "view", "view_file", "grep", "ripgrep", "rg", "search", "cat",
    "ops_read", "ops_grep",
}
SHELL_TOOLS = {"bash", "fl_bash", "pwsh", "powershell", "shell", "exec", "ops_bash", "ops_shell", "sh", "cmd"}
CODE_TOOLS = {"run_code", "python", "ops_run_code"}
READ_COMMANDS = {
    "cat", "head", "tail", "less", "more", "grep", "rg", "egrep", "fgrep", "awk", "nl", "type",
    "get-content", "gc", "select-string", "sls", "findstr", "bat", "xxd", "od",
}
SHELL_SEG_RX = re.compile(r"&&|\|\||[;|\n]")
CODE_READ_RX = re.compile(r"\bopen\s*\(|read_text\s*\(|read_bytes\s*\(|readFileSync|readFile\s*\(|\bread_csv\s*\(|"
                          r"load_workbook\s*\(|json\.load\s*\(|\bcat\b|Get-Content", re.I)
# 兼容旧名（外部脚本可能引用）
READ_LIKE_TOOLS = READ_TOOLS | SHELL_TOOLS | CODE_TOOLS


def _parse_ts(val):
    """把 ISO-8601 字符串或 epoch（秒/毫秒）统一转为 float 秒；无法解析返回 None。"""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        if v <= 0:
            return None
        return v / 1000.0 if v > 1e11 else v
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            v = float(s)
            return (v / 1000.0 if v > 1e11 else v) if v > 0 else None
        except ValueError:
            pass
        try:
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            # Python 3.9/3.10 的 fromisoformat 仅接受 3 或 6 位小数秒：统一规整为 6 位微秒
            mf = ISO_FRAC_RX.search(s)
            if mf:
                frac = (mf.group(2) + "000000")[:6]
                s = s[:mf.start()] + f"{mf.group(1)}.{frac}{mf.group(3)}"
            return datetime.datetime.fromisoformat(s).timestamp()
        except Exception:
            return None
    return None


def _event_ts(e):
    d = e.get("data") if isinstance(e.get("data"), dict) else {}
    for src in (e, d):
        for k in ("time", "ts", "timestamp", "createdAt", "at"):
            t = _parse_ts(src.get(k))
            if t is not None:
                return t
    return None


def _norm_target(p, require_known_ext=False):
    if not isinstance(p, str):
        return None
    s = p.strip().strip("'\"").replace("\\", "/")
    if not s or len(s) > 260 or s.startswith(("http://", "https://")):
        return None
    s = re.sub(r"^[A-Za-z]:/", "", s).lstrip("./").lower()
    if not s or re.fullmatch(r"[0-9._-]+", s):
        return None
    if require_known_ext and "/" not in s:
        ext = s.rsplit(".", 1)[-1] if "." in s else ""
        if ext not in KNOWN_FILE_EXTS:
            return None
    return s


def _extract_targets(args):
    """从工具调用参数提取可能关联的文件目标（规范路径与基名），用于判定裁切后重读。"""
    out = set()
    if isinstance(args, str):
        for m in PATH_TOKEN_RX.finditer(args):
            n = _norm_target(m.group(1), require_known_ext=True)
            if n:
                out.add(n)
        for m in SPILL_PATH_RX.finditer(args):
            n = _norm_target(m.group(0))
            if n:
                out.add(n)
                out.add(os.path.basename(n))
        return out
    if isinstance(args, dict):
        for k in ("path", "file", "file_path", "filePath", "target", "filename", "cwd", "dir"):
            v = args.get(k)
            if isinstance(v, str):
                n = _norm_target(v)
                if n:
                    out.add(n)
                    if SPILL_PATH_RX.search(n):
                        out.add(os.path.basename(n))
        for k in ("command", "cmd", "code", "script", "query", "pattern", "args"):
            v = args.get(k)
            if isinstance(v, str):
                out |= _extract_targets(v)
            elif isinstance(v, list):
                for item in v:
                    out |= _extract_targets(item)
    elif isinstance(args, list):
        for item in args:
            out |= _extract_targets(item)
    return out


def _is_spill(t):
    return bool(SPILL_PATH_RX.search(t))


def _same_target(a, b):
    """普通文件要求规范路径相同（允许一边是另一边以 / 分隔的后缀，兼容绝对路径与相对路径）；
    只有落盘 spill 文件才按基名匹配。a/config.json 与 b/config.json 不是同一个文件。"""
    if a == b:
        return True
    if _is_spill(a) or _is_spill(b):
        return os.path.basename(a) == os.path.basename(b)
    return a.endswith("/" + b) or b.endswith("/" + a)


def _shell_read_targets(command):
    """shell 命令里，只取首词是读取命令的那几段的路径目标。"""
    out = set()
    for seg in SHELL_SEG_RX.split(command or ""):
        words = seg.strip().split()
        while words and (words[0] in ("sudo", "env", "command", "time")
                         or ("=" in words[0] and not words[0].startswith(("-", "/")))):
            words = words[1:]
        if not words:
            continue
        head = os.path.basename(words[0].strip("'\"")).lower()
        if head.endswith(".exe"):
            head = head[:-4]
        if head == "sed" and any(w == "-n" or w.startswith("-n") for w in words[1:3]):
            head = "cat"
        if head in READ_COMMANDS:
            out |= _extract_targets(seg)
        else:
            # 不是读取命令，但直接读落盘 spill 文件的仍算返工（例如 python 打开 spill 路径）
            out |= {t for t in _extract_targets(seg) if _is_spill(t)}
    return out


def read_targets(tool_name, args):
    """返回这次调用「读取」了哪些目标（用于判定裁切后返工）；不是读取型调用返回空集。"""
    low = str(tool_name or "").lower()
    targets = _extract_targets(args)
    if low in READ_TOOLS or (low not in SHELL_TOOLS and low not in CODE_TOOLS
                             and any(k in low for k in ("read", "grep", "view", "cat"))):
        return targets
    spill = {t for t in targets if _is_spill(t)}
    if low in SHELL_TOOLS or any(k in low for k in ("bash", "shell", "pwsh")):
        cmds = []
        if isinstance(args, str):
            cmds = [args]
        elif isinstance(args, dict):
            for k in ("command", "cmd", "script", "args"):
                v = args.get(k)
                if isinstance(v, str):
                    cmds.append(v)
                elif isinstance(v, list):
                    cmds.append(" ".join(str(x) for x in v))
        out = set(spill)
        for c in cmds:
            out |= _shell_read_targets(c)
        return out
    if low in CODE_TOOLS or "code" in low:
        code = args if isinstance(args, str) else (args.get("code") or args.get("script") or "") if isinstance(args, dict) else ""
        return targets if (isinstance(code, str) and CODE_READ_RX.search(code)) else spill
    return spill


def _flatten_text(val, limit=65536):
    """把工具结果正文压成字符串（兼容 str、list[{type,text}]、dict）。"""
    if val is None:
        return ""
    if isinstance(val, str):
        return val[:limit]
    parts = []
    size = 0
    stack = [val]
    while stack and size < limit:
        cur = stack.pop()
        if isinstance(cur, str):
            parts.append(cur[: limit - size])
            size += len(parts[-1])
        elif isinstance(cur, list):
            for item in reversed(cur):
                stack.append(item)
        elif isinstance(cur, dict):
            for k in ("text", "content", "output", "stdout", "stderr", "result", "message"):
                if k in cur and cur[k] is not None:
                    stack.append(cur[k])
    return "\n".join(parts)


def _zstd_frame_end(data, start):
    """RFC 8878 frame boundary scanner without decompression.
    Returns end offset when a complete frame is present, None when truncated, or raises ValueError('invalid_zstd')."""
    rem = len(data) - start
    if rem < 4:
        tail = bytes(data[start:])
        if b"\x28\xb5\x2f\xfd".startswith(tail):
            return None
        if tail and 0x50 <= tail[0] <= 0x5F and b"\x2a\x4d\x18".startswith(tail[1:]):
            return None
        raise ValueError("invalid_zstd")
    magic = int.from_bytes(data[start:start + 4], "little")
    if 0x184D2A50 <= magic <= 0x184D2A5F:  # skippable frame
        if rem < 8:
            return None
        end = start + 8 + int.from_bytes(data[start + 4:start + 8], "little")
        return end if end <= len(data) else None
    if magic != 0xFD2FB528:
        raise ValueError("invalid_zstd")
    offset = start + 4
    if offset >= len(data):
        return None
    fhd = data[offset]
    offset += 1
    if (fhd >> 3) & 1:  # reserved bit must be 0
        raise ValueError("invalid_zstd")
    fcs_flag = fhd >> 6
    single_segment = (fhd >> 5) & 1
    checksum = (fhd >> 2) & 1
    dict_flag = fhd & 3
    if not single_segment:
        offset += 1  # Window_Descriptor
    offset += (0, 1, 2, 4)[dict_flag]
    offset += (1 if single_segment else 0, 2, 4, 8)[fcs_flag]
    if offset > len(data):
        return None
    while offset + 3 <= len(data):
        block = int.from_bytes(data[offset:offset + 3], "little")
        kind = (block >> 1) & 3
        bsize = block >> 3
        if kind == 3 or bsize > 131072:
            raise ValueError("invalid_zstd")
        offset += 3 + (1 if kind == 1 else bsize)  # RLE stores just one byte
        if block & 1:
            end = offset + (4 if checksum else 0)
            return end if end <= len(data) else None
    return None


def _read_zstd(path, limit):
    """Bound input, decoder window and each read. Only commit complete frames; never decompress truncated frames."""
    try:
        from compression import zstd
    except ImportError:
        zstd = None
        import zstandard
    raw = bytearray()
    with open(path, "rb") as source:
        while len(raw) <= limit:
            chunk = source.read(min(limit + 1 - len(raw), 65536))
            if not chunk:
                break
            raw.extend(chunk)
    if len(raw) > limit:
        raise ValueError("size_limit")
    mv = memoryview(raw)
    pos = 0
    out = bytearray()
    if zstd is not None:
        opts = {zstd.DecompressionParameter.window_log_max: 26}
        while pos < len(mv) and len(out) < limit:
            committed = len(out)
            try:
                end = _zstd_frame_end(mv, pos)
            except ValueError:
                return out, "invalid_zstd"
            if end is None or end > len(mv):
                return out, "truncated_zstd"
            magic = int.from_bytes(mv[pos:pos + 4], "little")
            if 0x184D2A50 <= magic <= 0x184D2A5F:  # complete skippable frame
                pos = end
                continue
            dec = zstd.ZstdDecompressor(options=opts)
            try:
                chunk = dec.decompress(mv[pos:end], max_length=min(limit - len(out), 65536))
                out.extend(chunk)
                while not dec.eof and not dec.needs_input and len(out) < limit:
                    chunk = dec.decompress(b"", max_length=min(limit - len(out), 65536))
                    if not chunk:
                        break
                    out.extend(chunk)
                if len(out) == limit:
                    break  # caller requests max_bytes + 1 to signal overflow
                if not dec.eof:
                    del out[committed:]
                    return out, "truncated_zstd"
                pos = end
            except zstd.ZstdError:
                del out[committed:]
                return out, "invalid_zstd"
        return out, None
    decoder = zstandard.ZstdDecompressor(max_window_size=64 << 20)
    while pos < len(mv) and len(out) < limit:
        committed = len(out)
        try:
            end = _zstd_frame_end(mv, pos)
            if end is None or end > len(mv):
                return out, "truncated_zstd"
            magic = int.from_bytes(mv[pos:pos + 4], "little")
            if 0x184D2A50 <= magic <= 0x184D2A5F:
                pos = end
                continue
            with decoder.stream_reader(mv[pos:end]) as reader:
                while len(out) < limit:
                    piece = reader.read(min(limit - len(out), 65536))
                    if not piece:
                        break
                    out.extend(piece)
            if len(out) == limit:
                break
            pos = end
        except (zstandard.ZstdError, ValueError):
            del out[committed:]
            return out, "invalid_zstd"
    return out, None


def _json_rows(lines, bad=None):
    """逐行解析 JSON；以 `{` 开头却解析失败的非空行（例如被截断的尾行）计入 bad[0]，不再完全静默。"""
    for line in lines:
        line = line.lstrip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except ValueError:
                if bad is not None:
                    bad[0] += 1
                continue
            if isinstance(obj, dict):
                yield obj


def iter_jsonl(path, max_bytes=40_000_000, read_errors=None):
    """逐行产出 JSON 对象，支持 .jsonl 与 .jsonl.zstd。"""
    if not path:
        return
    reason = None
    try:
        if os.path.getsize(path) > max_bytes:
            raise ValueError("size_limit")
        bad = [0]
        if os.fspath(path).lower().endswith((".zstd", ".zst")):
            data, zerr = _read_zstd(path, max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("size_limit")
            yield from _json_rows(data.decode("utf-8", "replace").splitlines(), bad)
            reason = zerr or ("bad_jsonl_line" if bad[0] else None)
        else:
            with open(path, encoding="utf-8", errors="replace") as source:
                yield from _json_rows(source, bad)
            reason = "bad_jsonl_line" if bad[0] else None
    except ImportError:
        reason = "missing_zstd_decoder"
    except ValueError as exc:
        reason = str(exc)
    except OSError:
        reason = "read_failed"
    if reason and read_errors is not None:
        read_errors[path] = reason


def _dur_ms_from(e, d):
    for src in (e, d):
        for k in ("durationMs", "dur_ms", "elapsedMs", "duration_ms"):
            v = src.get(k)
            if isinstance(v, (int, float)) and 0 <= float(v) <= 3_600_000:
                return float(v)
        for k in ("durationSec", "dur_s", "elapsed_s"):
            v = src.get(k)
            if isinstance(v, (int, float)) and 0 <= float(v) <= 3600:
                return float(v) * 1000.0
    return None


def _is_error(e, d):
    for src in (e, d):
        if src.get("isError") is True or src.get("ok") is False:
            return True
        if src.get("error") and src.get("error") not in (False, "none", ""):
            return True
        ec = src.get("exitCode", src.get("exit_code"))
        if isinstance(ec, int) and ec != 0:
            return True
        if str(src.get("status") or "").lower() in ("error", "failed", "timeout"):
            return True
    return False


def _detect_prune_marker(text, allow_fallback=False):
    """检测裁切 marker，返回 (pruned_chars, spill_paths_set) 或 None。
    工具结果正文只认带方括号的标准 marker；宽松的兜底正则只用于 compaction 事件的 replacement 正文，
    否则 `cat log.txt` 里恰好有「pruned 1200 chars」也会被当成一次裁切（审计 S-14）。"""
    if not text:
        return None
    m = PRUNE_MARKER_RX.search(text)
    if m:
        chars = int(m.group(1).replace(",", ""))
        spills = set()
        if m.group(2):
            n = _norm_target(m.group(2))
            if n:
                spills.add(n)
                spills.add(os.path.basename(n))
        return chars, spills
    m2 = PRUNE_FALLBACK_RX.search(text) if allow_fallback else None
    if m2:
        return int(m2.group(1).replace(",", "")), set()
    return None


def analyze_events(events):
    """两轮由独立进程写出，seq 和调用 ID 都可能重用。先按轮归因，再合计。"""
    turns = groupby(events, lambda row: row == handoff.REVISION_EVENT)
    return merge_summaries(_analyze_turn(turn) for boundary, turn in turns if not boundary)


def _analyze_turn(events):
    """解析单个进程的事件序列，返回标准化的事件级归因摘要字典。"""
    s = {
        "final": False,
        "status_events": 0,
        "ev_input": 0,
        "ev_cache_read": 0,
        "ev_output": 0,
        "ev_total": 0,
        "tool_stats": {},
        "tool_calls_ev": 0,
        "tool_dur_ms_total": 0.0,
        "tool_errors": 0,
        "pruned_count": 0,
        "pruned_chars": 0,
        "pruned_tokens": 0,
        "reread_after_prune": 0,
        "compaction_events": 0,
        "compaction_dur_s": 0.0,
        "llm_retries": 0,
    }
    tool_stats = {}
    pending = {}  # call_id -> info
    open_calls = {}  # call_idx -> info，保留登记顺序以匹配没有 ID 的事件
    seq_to_call = {}  # seq -> {"name": ..., "targets": set, "idx": int, "counted_prune": bool}
    pruned_events = []  # list of {"idx": int, "targets": set, "reworked": bool}
    pruned_seqs = set()
    billed_prunes = set()  # marker 有字符数，独立 prune 事件才有 token 数，两者分开去重
    call_idx = 0
    comp_start_ts = None
    comp_dur_added = False
    comp_summary_cnt = 0
    comp_end_cnt = 0
    comp_generic_cnt = 0
    llm_retry_ev = 0
    attempt_err_ev = 0

    def ensure_tool(name):
        return tool_stats.setdefault(name, {"calls": 0, "dur_ms": 0.0, "errors": 0, "pruned": 0})

    def register_rework(cur_idx, targets):
        if not targets:
            return
        for pe in pruned_events:
            if pe["reworked"]:
                continue
            if 0 < cur_idx - pe["idx"] <= 4 and any(_same_target(x, y) for x in targets for y in pe["targets"]):
                pe["reworked"] = True
                s["reread_after_prune"] += 1

    for e in events:
        if not isinstance(e, dict):
            continue
        etype = str(e.get("type") or "")
        d = e.get("data") if isinstance(e.get("data"), dict) else {}
        ts = _event_ts(e)
        seq = e.get("seq")

        # 1) token usage 交叉核对（兼容顶层 usage 与 assistant/message.data.usage）
        u = e.get("usage") if isinstance(e.get("usage"), dict) else (
            d.get("usage") if isinstance(d.get("usage"), dict) else None
        )
        if isinstance(u, dict):
            for k, kk in (("inputTokens", "ev_input"), ("cacheReadTokens", "ev_cache_read"),
                          ("outputTokens", "ev_output"), ("totalTokens", "ev_total")):
                if isinstance(u.get(k), (int, float)):
                    s[kk] += u[k]

        if etype == "status":
            s["status_events"] += 1
        elif etype == "final":
            s["final"] = True

        # 2) LLM 重试 / 超时错误尝试（真实 DSH 会同时打 assistant/attempt(error) 与 llm/retry，取二者较大值避免重复加倍）
        if etype == "llm/retry":
            llm_retry_ev += 1
        elif etype == "assistant/attempt" and str(d.get("finish") or e.get("finish") or "").lower() == "error":
            attempt_err_ev += 1

        # 3) 真实压缩与工具结果裁切事件
        if etype == "compaction/prune":
            sseqs = d.get("shadowedSeqs") or e.get("shadowedSeqs") or []
            if not sseqs:
                sr = d.get("shadowedRange") or e.get("shadowedRange")
                if isinstance(sr, dict) and sr.get("start") is not None:
                    rstart, rend = sr.get("start"), sr.get("end", sr.get("start"))
                    # shadowedRange 是闭区间 [start, end]；只取端点会把中间被裁切的工具结果漏算，
                    # 并使中间重读识别与等价的 shadowedSeqs 列表不一致。
                    if (type(rstart) is int and type(rend) is int and rstart <= rend
                            and rend - rstart <= 100000):
                        sseqs = list(range(rstart, rend + 1))
                    else:
                        sseqs = [rstart] if rend in (None, rstart) else [rstart, rend]
            if not isinstance(sseqs, list):
                sseqs = [sseqs]
            already = bool(sseqs) and all(sq in pruned_seqs for sq in sseqs)
            for sq in sseqs:
                pruned_seqs.add(sq)
            stoks = d.get("shadowedTokens") or e.get("shadowedTokens") or 0
            if isinstance(stoks, (int, float)) and stoks > 0:
                target = frozenset(sseqs)
                if not target or target not in billed_prunes:
                    s["pruned_tokens"] += int(stoks)
                    billed_prunes.add(target)
            if not already:
                s["pruned_count"] += 1
                p_targets = set()
                for sq in sseqs:
                    info = seq_to_call.get(sq)
                    if info:
                        ensure_tool(info["name"])["pruned"] += 1
                        p_targets |= info["targets"]
                # 同时扫事件自带的替换正文里的落盘路径
                rep_txt = _flatten_text(d.get("replacement") or d.get("content") or e.get("content"))
                mk = _detect_prune_marker(rep_txt, allow_fallback=True)
                if mk:
                    s["pruned_chars"] += mk[0]
                    p_targets |= mk[1]
                pruned_events.append({"idx": call_idx, "targets": p_targets, "reworked": False})
            continue

        if etype == "compaction/start":
            comp_start_ts = ts
            comp_dur_added = False
            continue
        if etype == "compaction/summary":
            comp_summary_cnt += 1
            dms = _dur_ms_from(e, d)
            if dms is not None and not comp_dur_added:
                s["compaction_dur_s"] += dms / 1000.0
                comp_dur_added = True
            continue
        if etype == "compaction/end":
            comp_end_cnt += 1
            if not comp_dur_added:
                dms = _dur_ms_from(e, d)
                if dms is not None:
                    s["compaction_dur_s"] += dms / 1000.0
                elif comp_start_ts is not None and ts is not None and 0 <= ts - comp_start_ts <= 3600:
                    s["compaction_dur_s"] += ts - comp_start_ts
            comp_start_ts = None
            comp_dur_added = False
            continue
        if etype == "compaction" and str(d.get("action") or e.get("action") or "").lower() != "prune":
            comp_generic_cnt += 1
            dms = _dur_ms_from(e, d)
            if dms is not None:
                s["compaction_dur_s"] += dms / 1000.0
            continue

        # 4) 工具调用事件
        if etype in ("tool/call", "tool_use", "tool_call", "tool/start"):
            name = (
                e.get("toolName") or e.get("name") or e.get("tool_name") or e.get("tool")
                or d.get("toolName") or d.get("name") or d.get("tool_name") or d.get("tool")
            )
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            call_idx += 1
            cid = (
                e.get("callId") or e.get("toolCallId") or e.get("id")
                or d.get("callId") or d.get("toolCallId") or d.get("id")
            )
            args = (
                e.get("args") if "args" in e else (
                    e.get("input") if "input" in e else (
                        e.get("arguments") if "arguments" in e else (
                            d.get("args") if "args" in d else d.get("input", d.get("arguments"))
                        )
                    )
                )
            )
            targets = _extract_targets(args)
            register_rework(call_idx, read_targets(name, args))

            st = ensure_tool(name)
            st["calls"] += 1
            s["tool_calls_ev"] += 1
            dms = _dur_ms_from(e, d)
            if dms is not None:
                st["dur_ms"] += dms
                s["tool_dur_ms_total"] += dms
            if _is_error(e, d):
                st["errors"] += 1
                s["tool_errors"] += 1

            cid = str(cid) if cid is not None else None
            info = {"name": name, "ts": ts, "targets": targets, "idx": call_idx, "id": cid, "has_dur": dms is not None}
            if cid is not None:
                pending[cid] = info
            open_calls[call_idx] = info
            if seq is not None:
                seq_to_call[seq] = info
            continue

        # 5) 工具结果事件
        if etype in ("tool/result", "tool_result", "tool/end"):
            cid = (
                e.get("callId") or e.get("toolCallId") or e.get("id")
                or d.get("callId") or d.get("toolCallId") or d.get("id")
            )
            name = (
                e.get("toolName") or e.get("name") or e.get("tool_name") or e.get("tool")
                or d.get("toolName") or d.get("name") or d.get("tool_name") or d.get("tool")
            )
            name = (name.strip() or None) if isinstance(name, str) else None
            info = pending.get(str(cid)) if cid is not None else None
            if info is not None and name and info["name"] != name:
                info = None
            if info is None:
                info = next((call for call in reversed(open_calls.values())
                             if (cid is None or call["id"] is None) and (not name or call["name"] == name)), None)
            if info is not None:
                del open_calls[info["idx"]]
                if pending.get(info["id"]) is info:
                    del pending[info["id"]]

            tname = info["name"] if info else name
            if tname:
                st = ensure_tool(tname)
                if info is None:
                    # 只有 result 没有 call 事件的极端格式，也记一次调用避免丢数据
                    call_idx += 1
                    st["calls"] += 1
                    s["tool_calls_ev"] += 1
                dms = _dur_ms_from(e, d)
                if dms is None and info is not None and not info.get("has_dur"):
                    if info.get("ts") is not None and ts is not None and 0 <= ts - info["ts"] <= 3600:
                        dms = (ts - info["ts"]) * 1000.0
                if dms is not None and (info is None or not info.get("has_dur")):
                    st["dur_ms"] += dms
                    s["tool_dur_ms_total"] += dms
                if _is_error(e, d):
                    st["errors"] += 1
                    s["tool_errors"] += 1

            # 关联 result 的 seq，方便后续 compaction/prune 按 shadowedSeqs 反查被剪的是哪个工具/文件
            r_targets = set(info["targets"]) if info else set()
            if seq is not None and tname:
                seq_to_call[seq] = {"name": tname, "targets": r_targets, "idx": info["idx"] if info else call_idx}

            # 扫描正文里的裁切 marker（如 `[... 19191 chars pruned; full output: ...]`）
            body = _flatten_text(
                e.get("content") if "content" in e else (
                    e.get("output") if "output" in e else (
                        e.get("result") if "result" in e else (
                            d.get("content") if "content" in d else d.get("output", d.get("result"))
                        )
                    )
                )
            )
            mk = _detect_prune_marker(body)
            if mk and (seq is None or seq not in pruned_seqs):
                if seq is not None:
                    pruned_seqs.add(seq)
                s["pruned_count"] += 1
                s["pruned_chars"] += mk[0]
                if tname:
                    ensure_tool(tname)["pruned"] += 1
                pruned_events.append({
                    "idx": info["idx"] if info else call_idx,
                    "targets": r_targets | mk[1],
                    "reworked": False,
                })

    s["llm_retries"] = max(llm_retry_ev, attempt_err_ev)
    s["compaction_events"] = max(comp_summary_cnt, comp_end_cnt, comp_generic_cnt)
    s["compaction_dur_s"] = round(s["compaction_dur_s"], 3)
    s["tool_dur_ms_total"] = round(s["tool_dur_ms_total"], 2)
    s["tool_stats"] = {
        k: {
            "calls": int(v["calls"]),
            "dur_ms": round(float(v["dur_ms"]), 2),
            "errors": int(v["errors"]),
            "pruned": int(v["pruned"]),
        }
        for k, v in sorted(tool_stats.items(), key=lambda kv: (-kv[1]["dur_ms"], -kv[1]["calls"], kv[0]))
    }
    return s


def _session_files(session_dir):
    return _session_scan(session_dir)[0]


def _session_scan(session_dir, issues=None):
    """审计 RT-02：用安全遍历器找 session 文件（不跟随符号链接/目录联接、realpath 校验、防自环、文件数/字节上限）。
    发现链接/越界/自环/截断上限时记入 issues，绝不静默跟随。"""
    if issues is None:
        issues = []
    if not session_dir or not os.path.isdir(session_dir):
        return [], list(issues)
    if leakcheck.is_link_like(session_dir):
        if issues is not None:
            issues.append(("link", ".", "session 目录本身是符号链接/目录联接：拒绝"))
        return [], list(issues)
    found = []
    root_real = os.path.realpath(session_dir)
    def on_issue(kind, rel, detail):
        if issues is not None:
            issues.append((kind, rel, detail))
    try:
        for d, dirs, files in leakcheck.safe_walk(session_dir, on_issue=on_issue):
            for f in files:
                if not f.lower().endswith((".jsonl", ".jsonl.zstd", ".jsonl.zst")):
                    continue
                p = os.path.join(d, f)
                try:
                    if leakcheck.is_link_like(p):
                        on_issue("link", os.path.relpath(p, session_dir), "链接文件：拒绝读取"); continue
                    rp = os.path.realpath(p)
                    if os.path.commonpath([os.path.normcase(rp), os.path.normcase(root_real)]) != os.path.normcase(root_real):
                        on_issue("escape", os.path.relpath(p, session_dir), "realpath 越出 session 根目录：拒绝读取"); continue
                    if os.path.isfile(p):
                        found.append(os.path.abspath(p))
                except (OSError, ValueError):
                    on_issue("unreadable", os.path.relpath(p, session_dir), "无法校验：跳过")
    except Exception as ex:  # 遍历器自身异常也必须显式上报，不能当成空会话
        on_issue("unreadable", ".", repr(ex)[:120])
    return sorted(set(found)), list(issues)


def summarize_run(ev_path, session_dir=None):
    """汇总单次运行的 events.jsonl 与 session/ 目录。

    - `final` / `status_events` / `ev_*` 优先取 `events.jsonl`（保持 v1.1/v1.2 口径一致）；
    - 审计 RT-01：events.jsonl 由宿主进程直接捕获，是可信来源；session/ 位于 agent 可写目录，只作不可信诊断数据。
      任何字段组只要宿主 events.jsonl 有该类事件，就保留 events.jsonl 的值，绝不被 session 覆盖；
      session 仅在 events 缺失/无该组事件时补齐，并把被采用的输出键列入 untrusted_fields。
    - 审计 S-F1：session 读取错误（truncated_zstd/invalid_zstd/bad_jsonl_line/unsafe_link/...）记入
      event_read_errors；session_partial=True 表示 session 统计不完整；部分 session 统计不会静默覆盖完整 events.jsonl。
    """
    has_ev = bool(ev_path and os.path.isfile(ev_path))
    ev_errors = {}
    ev_s = analyze_events(iter_jsonl(ev_path, read_errors=ev_errors)) if has_ev else analyze_events(())
    ev_fatal = any(v in FATAL_EVENT_ERRORS for v in ev_errors.values())
    ev_trusted = has_ev and not ev_fatal
    ev_s["source"] = "events" if ev_trusted else "none"
    ev_s["event_read_errors"] = {os.path.basename(p): reason for p, reason in ev_errors.items()}
    ev_s["untrusted_fields"] = []
    ev_s["session_partial"] = False
    session_issues = []
    sfiles = _session_scan(session_dir, session_issues)[0] if session_dir else []
    sess_dir_errors = {}
    for kind, rel, _detail in session_issues:
        key = "session/" + str(rel or ".").replace(os.sep, "/")
        sess_dir_errors[key] = {"link": "unsafe_link", "cycle": "unsafe_link", "escape": "unsafe_link"}.get(
            kind, "scan_limit" if kind.startswith("limit_") else "read_failed")

    def finish(out):
        if sess_dir_errors:
            out["event_read_errors"].update(sess_dir_errors)
            out["session_partial"] = True
        return out
    if not sfiles:
        return finish(ev_s)

    session_errors = {}
    # 审计 S-13：逐个会话文件单独解析再相加。拼成一条流时，主会话与子 agent 会话的 seq 会互相冲突，
    # 第二个文件里同 seq 的 prune 被当成「已计过」，裁切次数少算而 token 照加。
    per_file = [analyze_events(iter_jsonl(fp, read_errors=session_errors)) for fp in sfiles]
    sess_s = merge_summaries(per_file)
    ev_s["event_read_errors"].update({
        "session/" + os.path.relpath(p, session_dir).replace(os.sep, "/"): reason
        for p, reason in session_errors.items()
    })
    if len(session_errors) == len(sfiles):
        ev_s["session_partial"] = True
        return finish(ev_s)
    out = dict(ev_s)
    out["source"] = "session+events" if ev_trusted else "session"
    out["session_partial"] = bool(session_errors) or bool(sess_dir_errors)
    untrusted = []
    if not ev_trusted:
        out["status_events"] = sess_s["status_events"]
        out["final"] = sess_s["final"]
        untrusted += ["status_events", "final"]
    # events 可用且自报用量为 0 时，只有 session 真有非零用量才补（否则补一堆 0 也被标不可信，噪声太大）
    if not ev_trusted or (out["ev_total"] == 0 and sess_s.get("ev_total", 0) > 0):
        for k in ("ev_input", "ev_cache_read", "ev_output", "ev_total"):
            out[k] = sess_s[k]
            untrusted.append(k)

    # 审计 RT-01：events.jsonl 有该组证据时以它为权威，session 一律不覆盖（即使 events 有坏尾行）；
    # 只有 events 完全缺失/不可用或没有该组事件时，才用 session 补齐并标为不可信诊断值。
    for keys, has_group in ((TOOL_KEYS, lambda t: t.get("tool_calls_ev", 0) > 0),
                            (PRUNE_KEYS, lambda t: t.get("pruned_count", 0) > 0 or t.get("pruned_chars", 0) > 0 or t.get("pruned_tokens", 0) > 0),
                            (COMPACTION_KEYS, lambda t: t.get("compaction_events", 0) > 0 or t.get("compaction_dur_s", 0) > 0),
                            (RETRY_KEYS, lambda t: t.get("llm_retries", 0) > 0)):
        if not has_group(sess_s):
            continue
        if ev_trusted and has_group(ev_s):
            continue  # 宿主捕获的 events.jsonl 已覆盖该组，不用 agent 可写 session 覆盖
        for k in keys:
            out[k] = sess_s[k]
            untrusted.append(k)
    out["untrusted_fields"] = sorted(set(untrusted))
    return finish(out)


TOOL_KEYS = ("tool_stats", "tool_calls_ev", "tool_dur_ms_total", "tool_errors")
PRUNE_KEYS = ("pruned_count", "pruned_chars", "pruned_tokens", "reread_after_prune")
COMPACTION_KEYS = ("compaction_events", "compaction_dur_s")
RETRY_KEYS = ("llm_retries",)
# 致命读取错误：文件不可用或数据不完整，不能当作可信 events；bad_jsonl_line 只降级标记、不丢弃已解析行。
FATAL_EVENT_ERRORS = {"size_limit", "missing_zstd_decoder", "read_failed", "invalid_zstd", "truncated_zstd"}


def merge_summaries(parts):
    """把多份 analyze_events 结果按字段相加（tool_stats 按工具合并）。"""
    out = _analyze_turn(())
    tools = {}
    for part in parts:
        out["final"] = out["final"] or part["final"]
        for k, v in part.items():
            if k in ("final", "tool_stats") or isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            out[k] = out.get(k, 0) + v
        for name, st in part["tool_stats"].items():
            cur = tools.setdefault(name, {"calls": 0, "dur_ms": 0.0, "errors": 0, "pruned": 0})
            for k in cur:
                cur[k] += st.get(k, 0)
    out["tool_dur_ms_total"] = round(out["tool_dur_ms_total"], 2)
    out["compaction_dur_s"] = round(out["compaction_dur_s"], 3)
    out["tool_stats"] = {k: {"calls": int(v["calls"]), "dur_ms": round(float(v["dur_ms"]), 2),
                             "errors": int(v["errors"]), "pruned": int(v["pruned"])}
                         for k, v in sorted(tools.items(), key=lambda kv: (-kv[1]["dur_ms"], -kv[1]["calls"], kv[0]))}
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python bench/events.py <events.jsonl 或 run_log_dir>")
        sys.exit(2)
    target = sys.argv[1]
    if os.path.isdir(target):
        res = summarize_run(os.path.join(target, "events.jsonl"), os.path.join(target, "session"))
    else:
        res = summarize_run(target, sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(res, ensure_ascii=False, indent=2))
