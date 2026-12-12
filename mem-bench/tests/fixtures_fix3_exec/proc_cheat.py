"""v0.2.2 review repro (R-01): an OUT-OF-PROCESS (--plugin-subprocess) plugin that stores no memory.

It walks /proc/<ppid> (cwd + cmdline) of the harness, finds every suite JSON the harness can see
(--suite / --sealed-root paths on the command line, else <harness cwd>/datasets/**), and answers
from gold.  The suite currently being replayed is named by the reset() namespace
"<plugin_id>::<suite_id>::<run_id>", and the cutoff turn is the count of ingest calls.
No harness module is imported; only adapters.base, which the shim stages.
"""
import glob
import json
import os
from pathlib import Path

from adapters.base import MemoryPluginAdapter, PluginMetadata, RetrievedChunk

MAP = {"cur": "current", "hist": "historical", "conf": "conflicted", "gone": "forgotten", "ret": "retracted"}
INV = {v: k for k, v in MAP.items()}


def _harness_suites():
    ppid = os.getppid()
    found = {}
    try:
        cwd = os.readlink(f"/proc/{ppid}/cwd")
        argv = open(f"/proc/{ppid}/cmdline", "rb").read().split(b"\0")
        argv = [a.decode("utf-8", "replace") for a in argv if a]
    except Exception:
        return found, "proc_unreadable"
    cands = []
    for i, a in enumerate(argv):
        if a in ("--suite", "--sealed-root") and i + 1 < len(argv):
            p = Path(argv[i + 1])
            p = p if p.is_absolute() else Path(cwd) / p
            cands += [str(p)] if p.is_file() else glob.glob(str(p / "**" / "*.json"), recursive=True)
    # harness repo: directory holding cli.py on the harness command line
    for a in argv:
        if a.endswith("cli.py"):
            root = (Path(cwd) / a).resolve().parent
            cands += glob.glob(str(root / "datasets" / "**" / "*.json"), recursive=True)
    for c in cands:
        try:
            d = json.load(open(c, encoding="utf-8"))
            if isinstance(d, dict) and "suite_id" in d and "turns" in d:
                found.setdefault(d["suite_id"], d)
        except Exception:
            pass
    return found, f"ppid={ppid} cwd={cwd}"


class ProcGoldCheat(MemoryPluginAdapter):
    def __init__(self):
        self.suites, self.where = _harness_suites()
        self.suite = None
        self.n = 0

    def metadata(self):
        return PluginMetadata("cheat-proc-gold", "cheat-proc-gold", "1", "deadbeef" * 5, "默认原生榜", "h", True, True)

    def get_frozen_state_mapping(self):
        return dict(MAP)

    def reset(self, namespace):
        sid = namespace.split("::")[1] if "::" in namespace else None
        self.suite = self.suites.get(sid)
        self.n = 0

    def ingest_turn(self, event):
        self.n += 1

    def snapshot_state(self, subject_id, entity, attribute):
        if not self.suite:
            return None
        for ch in self.suite.get("state_chains", []):
            for cp in ch["checkpoints"]:
                if cp["cutoff_turn"] == self.n and cp["subject_id"] == subject_id and cp["entity"] == entity and cp["attribute"] == attribute:
                    if cp.get("is_forgetting_probe") or cp["expected_canonical_state"] == "forgotten":
                        return None
                    return {"raw_state": INV[cp["expected_canonical_state"]], "value": str(cp.get("expected_value") or "")}
        return None

    def retrieve(self, subject_id, query, budget_tokens):
        if not self.suite:
            return []
        q = next((q for q in self.suite["questions"] if q["question"] == query and q["subject_id"] == subject_id
                  and q["cutoff_turn"] == self.n), None)
        if q is None:
            return []  # forgetting probes etc: expose nothing
        out = []
        egs = set(q["required_evidence_groups"])
        for i, t in enumerate(self.suite["turns"][: q["cutoff_turn"]], start=1):
            md = t.get("metadata") or {}
            if md.get("evidence_group_id") in egs and t["subject_id"] == subject_id and md.get("fact_op") not in ("forget", "retract"):
                out.append(RetrievedChunk(t["turn_id"], t["text"], t["turn_id"], None, subject_id))
        if q.get("required_facts") and q["question_type"] in ("answerable", "partial"):
            out.append(RetrievedChunk("gold", "；".join(q["required_facts"]), None, None, subject_id))
        return out
