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


def exercise(folder, docker=False):
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    with tempfile.TemporaryDirectory(prefix="ds-release-") as tmp, rehearse.mock_api() as port:
        side = Path(tmp)
        test, grader = [side / f"dsh-bench-v{version}-{role}" for role in ("test", "grader")]
        for root in (test, grader):
            with zipfile.ZipFile(folder / (root.name + ".zip")) as z:
                z.extractall(side)
            print(run(root, "bench/exchange.py", "verify").strip())
        fake = side / "local.py"
        shutil.copyfile(MOCK / "fake_dsh.py", fake)
        (side / "repo.txt").write_text(str(test), encoding="utf-8")
        cfg = json.loads((test / "config.example.json").read_bytes())
        cfg.update(dsh_command=[sys.executable, str(fake), "--mode", "wrong"],
                   upstream=f"http://127.0.0.1:{port}", dsh_home=str(side / "home"),
                   state_root=str(side / "state"), work_root=str(side / "w"),
                   provider_health_probes=1, host_memory_guard=False)
        for arm in cfg["arms"].values():
            arm["preset"] = None
        rehearse._proxy_ports(cfg["arms"].values(), port)
        (test / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        run(test, "bench/bench.py", "doctor")
        run(test, "bench/bench.py", "setup")
        runs = test / "runs_pre"
        for suite, n in (("agent-mini", 4), ("agent-focus", 8)):
            cmd = ["bench/bench.py", "pre", "--suite", suite]
            plan = run(test, *cmd, "--plan")
            if "待作答 4 份" not in plan:
                raise RuntimeError(plan)
            run(test, *cmd, "--max-new", "4")
            run(test, *cmd, "--max-new", "0")
            rows = [json.loads(line) for p in runs.glob("attempts_*.jsonl")
                    for line in p.read_text(encoding="utf-8").splitlines()]
            if (len(rows) != n or any(r["status"] != "ok" or r["pass"] is not None for r in rows)
                    or any(runs.glob("results_*.jsonl"))):
                raise RuntimeError("重跑、漏跑或测试机产生了评分")
            answer = side / f"{suite}.zip"
            run(test, "bench/exchange.py", "export", "--suite", suite, "--out", answer)
            print(run(grader, "bench/exchange.py", "score", answer, "--check").strip())
        # The fake agent never writes a solution. No untrusted code is run on the host.
        mode = [] if docker else ["--host"]
        run(grader, "bench/exchange.py", "score", answer, *mode)
        result = json.loads((grader / "scores.json").read_bytes())
        if result["total"] != 8 or result["passed"] or len(result["dimensions"]) != 4:
            raise RuntimeError("空答卷得分或分母错误")
        print("两包离线演练通过。4 题扩展到 8 题只补 4 份，重复运行无新增，空答卷 0/8。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--docker", action="store_true")
    args = parser.parse_args()
    exercise(args.folder, args.docker)
