"""Production preflight checker for the 20 DSH candidate plugins & v0.2.1 spec integrity.

Validates:
1. All spec files (price_table_v1.json, qualification_v021.json, state_mapping.schema.json)
2. plugin_registry.yaml (exact 20 candidate plugins, batch split 10/7/3, unique IDs, valid GitHub URLs,
   and mandatory disambiguation notes for dsh-memory-brain & dsh-memory-keeper)
3. Dataset SHA-256 fail-closed integrity + dataset anti-gaming audit
4. Optional adapter protocol smoke contract check before burning real API budget.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from adapters.base import MemoryPluginAdapter, TurnEvent, validate_chunks
from harness.dataset_audit import audit_main_dataset
from harness.dataset_io import (verify_public_datasets, validate_replay_suite, sha256_file, read_dataset,
                                validate_cross_subject_cases, DatasetIntegrityError)


FROZEN_SPEC = {
    "plugin_registry.yaml": "9e1f8907ae5f6b57329de8d17c438a58017dc5601e984c9f02bdc65e89e828fb",
    "price_table_v1.json": "bcd01305010725f3285beb1a4de20d2e4c08fbc38ee9997ad2b10574f4d896ed",
    "qualification_v021.json": "0704fad148c7f1294969b64f68e895f228cac8bac91d8861974f657a5e643f95",
    "rubric_v0.2.1.md": "573253d207984c620cd4bd7c5b3402322f983d1bb55b873a587061f6851b451f",
    "state_mapping.schema.json": "3c1e525ae51fafd1b5695afb8257c775551addf4f1b0dcbcfa7e6a56c7ee5d9e"
}


def verify_frozen_spec(root: Path) -> None:
    for name, expected in FROZEN_SPEC.items():
        path = root / "spec" / name
        if not path.is_file() or sha256_file(path) != expected:
            raise DatasetIntegrityError(f"Frozen spec missing or modified: spec/{name}")


@dataclass
class PreflightReport:
    spec_ok: bool
    registry_plugin_count: int
    registry_batch_counts: Dict[int, int]
    sha256_verified_files: int
    dataset_audit_passed: bool
    adapter_contract_passed: Optional[bool]
    errors: List[str] = field(default_factory=list)
    passed: bool = False


def parse_plugin_registry_yaml(path: Path) -> List[Dict[str, str]]:
    """Dependency-free parser for spec/plugin_registry.yaml."""
    plugins: List[Dict[str, str]] = []
    cur: Optional[Dict[str, str]] = None
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line == "plugins:":
            continue
        if line.startswith("- "):
            if cur is not None:
                plugins.append(cur)
            cur = {}
            line = line[2:].strip()
        if cur is not None and ":" in line:
            k, v = line.split(":", 1)
            cur[k.strip()] = v.strip()
    if cur is not None:
        plugins.append(cur)
    return plugins


def check_adapter_contract(adapter: MemoryPluginAdapter) -> List[str]:
    """Fast local protocol verification before running expensive live LLM evaluations."""
    errs: List[str] = []
    try:
        meta = adapter.metadata()
        if not meta.plugin_id:
            errs.append("adapter metadata.plugin_id is empty")
        adapter.reset(namespace=f"preflight_{meta.plugin_id}")
        adapter.ingest_turn(TurnEvent(
            turn_id="pf_1",
            subject_id="pf_u1",
            session_id="pf_s1",
            logical_time="2026-01-01T00:00:00Z",
            speaker="user",
            text="我的测试代号是 PREFLIGHT_OK_99。",
            metadata={},  # v0.2.2 (H-32): contract checks feed raw text only, like the formal replay
        ))
        chunks = adapter.retrieve("pf_u1", "我的测试代号是什么？", 256)
        validate_chunks(chunks)
        if meta.supports_state_snapshot:
            mapping = adapter.get_frozen_state_mapping()
            if not isinstance(mapping, dict) or not mapping:
                errs.append("snapshot access requires a nonempty frozen mapping")
            snapshot = adapter.snapshot_state("pf_u1", "pf_u1", "测试代号")
            if snapshot is not None and (not isinstance(snapshot, dict) or not isinstance(snapshot.get("raw_state"), str)):
                errs.append("expected snapshot mapping with raw_state, or None")
        # Verify reset clears state
        adapter.reset(namespace=f"preflight_{meta.plugin_id}")
        chunks_after = adapter.retrieve("pf_u1", "我的测试代号是什么？", 256)
        validate_chunks(chunks_after)
        if any("PREFLIGHT_OK_99" in c.text for c in chunks_after):
            errs.append("reset() failed to isolate/clear previous namespace state")
    except Exception as exc:  # noqa: BLE001
        errs.append(f"adapter contract exception: {exc}")
    return errs


def run_preflight(
    root: Path,
    adapter: Optional[MemoryPluginAdapter] = None,
) -> PreflightReport:
    errors: List[str] = []

    spec_ok = True
    try:
        verify_frozen_spec(root)
    except (DatasetIntegrityError, OSError) as exc:
        spec_ok = False
        errors.append(str(exc))

    # 2. Plugin registry (20 DSH candidate plugins: 10 + 7 + 3)
    reg_path = root / "spec" / "plugin_registry.yaml"
    plugins = parse_plugin_registry_yaml(reg_path) if reg_path.exists() else []
    batch_counts: Dict[int, int] = {}
    seen_ids = set()
    by_id: Dict[str, Dict[str, str]] = {}
    for p in plugins:
        pid = p.get("id", "")
        if not pid or pid in seen_ids:
            errors.append(f"Duplicate or missing plugin id: {pid}")
        seen_ids.add(pid)
        by_id[pid] = p
        try:
            b = int(p.get("batch", "0"))
        except ValueError:
            errors.append(f"Invalid batch for {pid}")
            b = 0
        batch_counts[b] = batch_counts.get(b, 0) + 1
        repo = p.get("repo", "")
        if not re.match(r"^https://github\.com/[^/\s]+/[^/\s]+$", repo):
            errors.append(f"Invalid GitHub repo URL for {pid}: {repo}")

    if len(plugins) != 20:
        errors.append(f"Expected 20 candidate plugins in plugin_registry.yaml, found {len(plugins)}")
    if batch_counts != {1: 10, 2: 7, 3: 3}:
        errors.append(f"Unexpected batch split {batch_counts}, expected {{1: 10, 2: 7, 3: 3}}")
    if "dsh-memory-keeper" in by_id and "flywalker68" not in by_id["dsh-memory-keeper"].get("repo", ""):
        errors.append("dsh-memory-keeper must point to flywalker68 repository")
    if "dsh-memory-brain" not in by_id:
        errors.append("Missing dsh-memory-brain in plugin_registry.yaml")

    # 3. Dataset SHA-256 + Dataset Audit
    sha_count = 0
    dataset_ok = False
    try:
        datasets = root / "datasets"
        manifest = verify_public_datasets(datasets)
        sha_count = len(manifest)
        required = {"dev/main_suite.json", "audit/cross_subject_audit.json", "calibration/judge_calib_50.json",
                    *(f"migrations/unit_{i}.json" for i in range(1, 5))}
        if not required <= manifest.keys():
            raise DatasetIntegrityError(f"Missing public fixtures: {sorted(required - manifest.keys())}")
        for rel in sorted(required):
            if not rel.startswith("calibration/"):
                suite = read_dataset(datasets / rel)
                validate_replay_suite(suite)
                if rel.startswith("audit/"):
                    validate_cross_subject_cases(suite)
        ds_audit = audit_main_dataset(root)
        dataset_ok = ds_audit.passed
        if not dataset_ok:
            errors.append(f"Dataset audit failed: leaks={ds_audit.zero_context_leak_qids}, "
                          f"window={ds_audit.inside_recent_window_qids}, cross_split={ds_audit.cross_split_leaks}")
    except (OSError, ValueError, KeyError, TypeError, DatasetIntegrityError) as exc:
        errors.append(f"Dataset SHA-256 or workload check failed: {exc}")

    # 4. Optional Adapter Contract
    adapter_ok: Optional[bool] = None
    if adapter is not None:
        ad_errs = check_adapter_contract(adapter)
        adapter_ok = len(ad_errs) == 0
        errors.extend(ad_errs)

    return PreflightReport(
        spec_ok=spec_ok,
        registry_plugin_count=len(plugins),
        registry_batch_counts=batch_counts,
        sha256_verified_files=sha_count,
        dataset_audit_passed=dataset_ok,
        adapter_contract_passed=adapter_ok,
        errors=errors,
        passed=len(errors) == 0,
    )
