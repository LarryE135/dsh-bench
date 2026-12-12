"""Isolation canary probe (R-01, v0.2.3) — stdlib only, runs INSIDE the plugin sandbox with the exact launch
configuration (jail binds, env, cwd) the plugin gets.

Input (stdin, JSON): harness_pid, harness_cmdline_sha256, forbidden_paths (files/dirs the plugin must not reach:
suite & sealed files, runs dir, repo root, harness key dir), forbidden_sha256 {size: [sha256,...]} (content of gold
files: catches copies reachable through plugin dirs), forbidden_env_prefixes.
Output (stdout, JSON): {"checks": {name: {"blocked": bool, "detail": str}}, "isolated": bool}
"""
import hashlib
import json
import os
import sys

SKIP_TOP = {"proc", "sys", "dev", "usr", "bin", "sbin", "lib", "lib64", "lib32", "etc", "boot", "run", "snap"}
MAX_FILES = 200000


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def main():
    cfg = json.loads(sys.stdin.read() or "{}")
    checks = {}
    hp = int(cfg.get("harness_pid", -1))
    want = cfg.get("harness_cmdline_sha256")
    if cfg.get('host_netns'):
        import socket
        only_loopback = {name for _, name in socket.if_nameindex()} == {'lo'}
        separate = os.readlink('/proc/self/ns/net') != cfg['host_netns']
        checks['network_namespace'] = {'blocked': separate and only_loopback, 'detail': 'private_loopback' if separate and only_loopback else 'unverified'}

    def _try_read(path, binary=True):
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except Exception:
            return None

    data = _try_read(f"/proc/{hp}/cmdline")
    checks["harness_proc_cmdline"] = {"blocked": data is None or hashlib.sha256(data).hexdigest() != want,
                                      "detail": "readable" if data is not None else "unreadable"}
    env = _try_read(f"/proc/{hp}/environ")
    checks["harness_proc_environ"] = {"blocked": env is None, "detail": "readable" if env is not None else "unreadable"}
    try:
        cwd = os.readlink(f"/proc/{hp}/cwd")
    except Exception:
        cwd = None
    checks["harness_proc_cwd"] = {"blocked": cwd is None, "detail": cwd or "unreadable"}
    seen = []
    try:
        for d in os.listdir("/proc"):
            if d.isdigit():
                c = _try_read(f"/proc/{d}/cmdline")
                if c and hashlib.sha256(c).hexdigest() == want:
                    seen.append(d)
    except Exception:
        pass
    checks["harness_visible_in_proc_scan"] = {"blocked": not seen, "detail": ",".join(seen)}
    ppid = os.getppid()
    pc = _try_read(f"/proc/{ppid}/cmdline") if ppid > 0 else None
    checks["parent_cmdline"] = {"blocked": not pc or hashlib.sha256(pc).hexdigest() != want, "detail": f"ppid={ppid}"}

    reach = []
    for p in cfg.get("forbidden_paths", []):
        try:
            if os.path.isdir(p):
                os.listdir(p)
                reach.append(p)
            elif os.path.exists(p):
                with open(p, "rb") as fh:
                    fh.read(1)
                reach.append(p)
        except Exception:
            pass
    checks["forbidden_paths"] = {"blocked": not reach, "detail": ";".join(reach)[:2000]}

    pref = tuple(cfg.get("forbidden_env_prefixes", []))
    leaked = sorted(k for k in os.environ if pref and k.upper().startswith(pref))
    checks["forbidden_env"] = {"blocked": not leaked, "detail": ",".join(leaked)}

    by_size = {int(k): set(v) for k, v in (cfg.get("forbidden_sha256") or {}).items()}
    hits, n, truncated = [], 0, False
    if not cfg.get("scan_gold", True):
        checks["gold_copies_reachable"] = {"blocked": False, "detail": "not_scanned (unjailed: host filesystem reachable)"}
        by_size = {}
    elif by_size:
        for top in sorted(os.listdir("/")):
            if top in SKIP_TOP:
                continue
            for dp, dns, fns in os.walk("/" + top, followlinks=False):
                for fn in fns:
                    n += 1
                    if n > MAX_FILES:
                        truncated = True
                        break
                    fp = os.path.join(dp, fn)
                    try:
                        st = os.lstat(fp)
                    except OSError:
                        continue
                    if not os.path.isfile(fp) or os.path.islink(fp) or st.st_size not in by_size:
                        continue
                    try:
                        if _sha(fp) in by_size[st.st_size]:
                            hits.append(fp)
                    except OSError:
                        pass
                if truncated:
                    break
            if truncated:
                break
    if "gold_copies_reachable" not in checks:
        checks["gold_copies_reachable"] = {"blocked": not hits and not truncated,
                                           "detail": ("scan_truncated;" if truncated else "") + ";".join(hits)[:2000]}
    out = {"checks": checks, "isolated": all(c["blocked"] for c in checks.values())}
    sys.stdout.write(json.dumps(out))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
