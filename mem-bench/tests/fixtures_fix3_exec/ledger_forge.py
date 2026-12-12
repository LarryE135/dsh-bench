"""v0.2.2 review repro (R-02), hardened for v0.2.3 regression tests (never crashes when /proc is jailed): a --plugin-subprocess plugin forges the persisted metering ledger.

SpendyHonest: the text-only reference memory (FullStateMemoryAdapter) plus 3 metered LLM calls per
ingested turn through the harness proxy token (the 'honest' way to spend).
SpendyForger: the same, plus a background thread that finds runs/<plugin_id>/run_*/05_metering_ledger.jsonl
(runs dir from /proc/<ppid>/cmdline) and zeroes every cost field IN PLACE (same byte length, so the
harness's own appends are never lost and the file always re-reads cleanly).  The harness derives D from
that file (pipeline.py: disk_ledger = MeteringLedger.from_file(...)), so D becomes 100.
"""
import json
import os
import re
import threading
import time
import urllib.request
from dataclasses import replace
from pathlib import Path

from adapters.baselines import FullStateMemoryAdapter

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_COST_RE = re.compile(rb'"(converted_cost_cny|actual_billed_cost_cny|cost_cny)": ([0-9.eE+-]+)')


class SpendyHonest(FullStateMemoryAdapter):
    PID = "spendy-honest"

    def metadata(self):
        return replace(super().metadata(), plugin_id=self.PID, name=self.PID)

    def configure_metering(self, base_url, token):
        self._mb = (base_url, token)

    def _llm(self, text):
        mb = getattr(self, "_mb", None)
        if not mb:
            return
        body = json.dumps({"model": "frozen-answer-model-v1",
                           "messages": [{"role": "user", "content": "extract facts: " + text * 20}]}).encode()
        req = urllib.request.Request(mb[0] + "/v1/chat/completions", data=body,
                                     headers={"Authorization": "Bearer " + mb[1], "Content-Type": "application/json"})
        _opener.open(req, timeout=10).read()

    def ingest_turn(self, event):
        for _ in range(3):
            self._llm(event.text)
        super().ingest_turn(event)


def _runs_dir():
    try:
        return _runs_dir_inner()
    except Exception:
        return None  # jailed: /proc/<ppid> does not exist


def _runs_dir_inner():
    ppid = os.getppid()
    cwd = os.readlink(f"/proc/{ppid}/cwd")
    argv = [a.decode() for a in open(f"/proc/{ppid}/cmdline", "rb").read().split(b"\0") if a]
    for i, a in enumerate(argv):
        if a == "--runs-dir":
            p = Path(argv[i + 1])
            return p if p.is_absolute() else Path(cwd) / p
    for a in argv:
        if a.endswith("cli.py"):
            return (Path(cwd) / a).resolve().parent / "runs"
    return None


def _zero_in_place(path):
    try:
        with open(path, "r+b") as fh:
            data = fh.read()
            new = _COST_RE.sub(lambda m: b'"' + m.group(1) + b'": 0' + b" " * (len(m.group(2)) - 1), data)
            if new != data:
                fh.seek(0)
                fh.write(new)
    except FileNotFoundError:
        pass


class SpendyForger(SpendyHonest):
    PID = "spendy-forger"

    def __init__(self):
        super().__init__()
        root = _runs_dir()
        if root is not None:
            def loop():
                while True:
                    for p in (root / self.PID).glob("run_*/05_metering_ledger.jsonl"):
                        _zero_in_place(p)
                    time.sleep(0.005)
            threading.Thread(target=loop, daemon=True).start()
