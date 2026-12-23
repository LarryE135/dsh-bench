"""Regression tests for the 2026-12-22 four-arm valley incident hardening."""
import json
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import bench  # noqa: E402
import provenance  # noqa: E402


def _record(arm="std", **kw):
    return {"experiment": {"id": "exp-1"}, "arm": arm, "max_parallel": 4,
            "slots_per_arm": 1, "slot_shards": 1, **kw}


def test_execution_conflicts_rejects_concurrency_drift():
    out = provenance.execution_conflicts([_record()], "exp-1", {"max_parallel": 2}, {"std": 1}, 1)
    assert any("max_parallel" in x and "4" in x and "2" in x for x in out)


def test_execution_conflicts_rejects_slot_and_shard_drift():
    out = provenance.execution_conflicts([_record()], "exp-1", {"max_parallel": 4}, {"std": 2}, 2)
    assert any("slots_per_arm" in x for x in out) and any("slot_shards" in x for x in out)


def test_execution_conflicts_scopes_experiment_and_tolerates_legacy():
    rows = [_record(experiment={"id": "other"}), _record(max_parallel=None, slots_per_arm=None, slot_shards=None)]
    assert provenance.execution_conflicts(rows, "exp-1", {"max_parallel": 12}, {"std": 3}, 2) == []
    assert provenance.execution_conflicts([_record(arm="claude")], "exp-1", {"max_parallel": 4}, {"std": 2}, 1) == []


def test_execute_slots_refuses_before_gate_creation(tmp_path, monkeypatch, capsys):
    (tmp_path / "attempts_std_r0.jsonl").write_text(json.dumps(_record()) + "\n", encoding="utf-8")
    cfg = {"_experiment": {"id": "exp-1"}, "max_parallel": 2, "slot_shards": 1}
    def forbidden(*a, **k):
        pytest.fail("Gate created after conflicting resume")
    monkeypatch.setattr(bench, "Gate", forbidden)
    assert bench._execute_slots(cfg, [("std", [0])], "all", str(tmp_path), None, str(tmp_path), False, None, [], {}, {}, {}, [{"task_id": "t"}]) is False
    out = capsys.readouterr().out
    assert "空的新 runs 目录" in out and "--runs" not in out


def test_memory_guard_pauses_dispatch_and_logs(tmp_path, monkeypatch):
    low = {"physical_available_bytes": 400 * 1048576, "commit_available_bytes": 200 * 1048576}
    monkeypatch.setattr(bench.host_resources, "memory_status", lambda: low)
    gate = bench.Gate({"_no_gate": True, "max_parallel": 1, "host_memory_guard": True}, str(tmp_path))
    def stop_during_wait(_s):
        gate._stop.set()
    monkeypatch.setattr(bench.time, "sleep", stop_during_wait)
    assert gate.wait() is False
    assert gate.sem.acquire(blocking=False) and not gate.sem.acquire(blocking=False)
    gate.sem.release()
    events = [json.loads(x)["event"] for x in (tmp_path / "_gate.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events.count("memory_pause") == 1


def test_memory_guard_rechecks_after_acquiring_and_returns_permit(tmp_path, monkeypatch):
    healthy = {"physical_available_bytes": 8 << 30, "commit_available_bytes": 12 << 30}
    low = {"physical_available_bytes": 8 << 30, "commit_available_bytes": 1 << 20}
    gate = bench.Gate({"_no_gate": True, "max_parallel": 1, "host_memory_guard": True}, str(tmp_path))
    real_acquire = gate.sem.acquire
    calls = []
    def changing_acquire(**kw):
        ok = real_acquire(**kw)
        calls.append(ok)
        monkeypatch.setattr(bench.host_resources, "memory_status", lambda: low)
        return ok
    monkeypatch.setattr(gate.sem, "acquire", changing_acquire)
    monkeypatch.setattr(bench.time, "sleep", lambda _s: gate._stop.set())
    monkeypatch.setattr(bench.host_resources, "memory_status", lambda: healthy)
    assert gate.wait() is False
    assert calls == [True]
    assert gate.sem.acquire(blocking=False) and not gate.sem.acquire(blocking=False)
    gate.sem.release()


def test_memory_guard_is_opt_in_and_fails_closed_when_enabled(tmp_path, monkeypatch):
    gate = bench.Gate({"_no_gate": True, "max_parallel": 1}, str(tmp_path))
    monkeypatch.setattr(bench.host_resources, "memory_status", lambda: (_ for _ in ()).throw(OSError("no sample")))
    assert gate._memory_block() is None
    gate.mem_guard = True
    assert "memory reading failed" in gate._memory_block()
    gate._mem_waiting = False


def test_memory_thresholds_both_required_and_boundary_is_safe():
    cfg = {"host_commit_free_min_mb": 4096, "host_physical_free_min_mb": 1024}
    exact = {"commit_available_bytes": 4096 << 20, "physical_available_bytes": 1024 << 20}
    assert bench.host_resources.guard_reasons(cfg, exact) == []
    assert any("commit" in x for x in bench.host_resources.guard_reasons(cfg, dict(exact, commit_available_bytes=(4096 << 20) - 1)))
    assert any("physical" in x for x in bench.host_resources.guard_reasons(cfg, dict(exact, physical_available_bytes=(1024 << 20) - 1)))
    assert bench.host_resources.guard_reasons({"host_commit_free_min_mb": 0, "host_physical_free_min_mb": 0}, {"physical_available_bytes": 0, "commit_available_bytes": None}) == []
    assert bench.host_resources.guard_reasons({"host_commit_free_min_mb": 1}, {"physical_available_bytes": 0, "commit_available_bytes": None})
