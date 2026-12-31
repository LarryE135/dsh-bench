#!/usr/bin/env python3
"""Exercise the two published ZIPs in fresh directories using only the local mock provider."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MOCK = ROOT / "bench" / "mock"
sys.path.insert(0, str(MOCK))
import rehearse  # noqa: E402


def run(root, *args):
    p = subprocess.run([sys.executable, "-X", "utf8", *args], cwd=root, env=rehearse.mock_env(str(root)),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if p.returncode:
        raise RuntimeError(f"{args} failed\n{p.stdout[-2000:]}\n{p.stderr[-1000:]}")
    return p.stdout


def exercise(folder, docker=False, real_dsh=False):
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    with tempfile.TemporaryDirectory(prefix="ds-release-") as tmp, rehearse.mock_api(with_server=True) as server:
        port = server.server_port
        side = Path(tmp)
        test, grader = [side / f"dsh-bench-v{version}-{role}" for role in ("test", "grader")]
        for root in (test, grader):
            with zipfile.ZipFile(folder / (root.name + ".zip")) as z:
                z.extractall(side)
            print(run(root, "bench/exchange.py", "verify").strip())
        cfg = json.loads((test / "config.example.json").read_bytes())
        cfg.update(upstream=f"http://127.0.0.1:{port}", dsh_home=str(side / "home"),
                   state_root=str(side / "state"), work_root=str(side / "w"),
                   provider_health_probes=1, provider_probe_s=1.0, provider_retry=0, host_memory_guard=False)
        if real_dsh:
            # Exercise the actual factory preset against an offline, text-only loopback provider.
            server.tools = 0
        else:
            fake = side / "local.py"
            shutil.copyfile(MOCK / "fake_dsh.py", fake)
            (side / "repo.txt").write_text(str(test), encoding="utf-8")
            cfg["dsh_command"] = [sys.executable, str(fake), "--mode", "wrong"]
            for arm in cfg["arms"].values():
                arm["preset"] = None
        rehearse._proxy_ports(cfg["arms"].values(), port)
        (test / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        run(test, "bench/bench.py", "doctor")
        run(test, "bench/bench.py", "setup")
        if server.post_count:
            raise RuntimeError("环境检查或 setup 请求了上游")
        if real_dsh:
            setup = json.loads((test / "runs/_setup/setup.json").read_bytes())
            std = setup["fidelity"]["std"]
            if std["preset"] != "standard" or std["rc"] != 0 or not setup.get("verified"):
                raise RuntimeError("真实 DSH 的 Standard 预设未经验证")
            print(f"DSH {setup['dsh_version']} 已通过 Standard 预设与本机启动检查")
        runs = test / "runs_pre"
        for suite, n in (("agent-mini", 4), ("agent-focus", 8), ("agent-v7", 12)):
            cmd = ["bench/bench.py", "pre", "--suite", suite]
            before = server.post_count
            plan = run(test, *cmd, "--plan")
            if "待作答 4 份" not in plan or server.post_count != before:
                raise RuntimeError(plan)
            run(test, *cmd, "--max-new", "4")
            after = server.post_count
            run(test, *cmd, "--max-new", "0")
            if after <= before or server.post_count != after:
                raise RuntimeError("本地模拟服务未收到作答请求，或重复运行仍然发起了请求")
            rows = [json.loads(line) for p in runs.glob("attempts_*.jsonl")
                    for line in p.read_text(encoding="utf-8").splitlines()]
            if (len(rows) != n or any(r["status"] != "ok" or r["pass"] is not None for r in rows)
                    or any(runs.glob("results_*.jsonl"))):
                raise RuntimeError(f"作答数量、状态或评分异常。{[(r['task_id'], r['status']) for r in rows]}")
            answer = side / f"{suite}.zip"
            run(test, "bench/exchange.py", "export", "--suite", suite, "--out", answer)
            print(run(grader, "bench/exchange.py", "score", answer, "--check").strip())
            # The local provider supplies no answers or file writes. Focus already covers Mini.
            if suite != "agent-mini":
                scores = side / f"{suite}-scores.json"
                mode = [] if docker else ["--host"]
                run(grader, "bench/exchange.py", "score", answer, "--out", scores, *mode)
                result = json.loads(scores.read_bytes())
                expected = 8 if suite == "agent-focus" else 4
                if result["total"] != expected or result["passed"] or len(result["dimensions"]) != 4:
                    raise RuntimeError(f"{suite} 空答卷得分或分母错误")
        print("两包离线演练通过。4 题扩展到 8 题只补 4 份，v7 单独选跑 4 题，重复运行无新增，空答卷 0/8 和 0/4。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--docker", action="store_true")
    parser.add_argument("--dsh", action="store_true", help="使用已安装的真实 DSH CLI 和本机模拟模型，检查默认预设")
    args = parser.parse_args()
    exercise(args.folder, args.docker, args.dsh)
