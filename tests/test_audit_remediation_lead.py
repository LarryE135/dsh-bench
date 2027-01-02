"""Lead integration regressions: high_trust=false grading results cannot enter formal scoring."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
sys.path.insert(0, str(BENCH))
import outcomes  # noqa: E402


def _row(arm, tid, rep):
    rid = f"{arm}-{tid}-{rep}"
    return {"arm": arm, "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "graded": True, "ts": 1,
            "pass": True, "status": "ok", "wall_s": 1, "dimension": "audit", "detail": {}, "task_sha": "v1"}


def test_usable_rejects_high_trust_false_by_default_compatible():
    base = {"status": "ok", "graded": True, "pass": True, "detail": {}}
    assert outcomes.usable(base) is True
    assert outcomes.usable({**base, "detail": {"high_trust": True}}) is True
    assert outcomes.usable({**base, "detail": {"high_trust": False}}) is False


def test_analyze_excludes_high_trust_false_and_warns(tmp_path):
    rows = []
    for arm in ("std", "ptc"):
        for i in range(30):
            row = _row(arm, f"T{i:02d}", 1)
            if arm == "std" and i == 0:
                row["detail"] = {"high_trust": False, "isolation": "in-process-legacy"}
            rows.append(row)
    (tmp_path / "results_x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    out, md = tmp_path / "r.json", tmp_path / "r.md"
    p = subprocess.run([sys.executable, str(BENCH / "analyze.py"), "--runs", str(tmp_path),
                        "--json-out", str(out), "--out", str(md)],
                       capture_output=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, (p.stdout, p.stderr)
    report = json.loads(out.read_text(encoding="utf-8"))
    text = md.read_text(encoding="utf-8")
    assert any("high_trust=false" in w for w in report["meta"]["warnings"]), report["meta"]
    assert "high_trust=false" in text
    assert "其他排除（含低信任）" in text
    std_health = next(h for h in report["health"] if h["arm"] == "std")
    assert std_health["blocked"] == std_health["low_trust"] == 1, std_health
    # Excluded high-trust record must not be counted as a scored pass.
    std_overview = next(a for a in report["overview"] if a["arm"] == "std")
    assert std_overview["n"] == 29, std_overview
