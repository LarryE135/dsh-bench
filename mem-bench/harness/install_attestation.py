"""Install and compatibility receipts from evaluator-selected independent runners."""

from hashlib import sha256
import json
from pathlib import Path

from harness import ed25519
from harness.integrity import canonical_json

PURPOSE = "membench-install-evidence-v1"


def verified_install_matrix(doc, trusted_keys, *, plugin_id, build, artifact, num_runs):
    payload = doc.get("attestation")
    if not isinstance(payload, dict) or payload.get("purpose") != PURPOSE:
        raise ValueError("Missing install evidence attestation")
    if (payload.get("plugin_id"), payload.get("plugin_build_sha256"), payload.get("plugin_artifact_sha256")) != (
        plugin_id, build, artifact or build
    ):
        raise ValueError(f"Install evidence for {plugin_id} describes a different build or artifact")
    try:
        public_key = bytes.fromhex(doc["public_key"])
        signature = bytes.fromhex(doc["signature"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid install evidence signature encoding") from exc
    signer = sha256(public_key).hexdigest()
    if signer not in trusted_keys or not ed25519.verify(public_key, canonical_json(payload), signature):
        raise ValueError("Untrusted install evidence")
    expected_runs = {f"run_{i}" for i in range(1, num_runs + 1)}
    per_run = payload.get("runs")
    combinations = payload.get("compatibility_environments")
    if (not isinstance(per_run, dict) or set(per_run) != expected_runs
            or not isinstance(combinations, list) or not combinations):
        raise ValueError("Install evidence must cover the exact run plan and environment matrix")
    environments = {}
    tuples = set()
    for record in combinations:
        if not isinstance(record, dict):
            raise ValueError("Invalid environment record")
        fields = [record.get(k) for k in ("id", "host", "runtime", "platform", "image_sha256")]
        if not all(isinstance(s, str) and s.strip() for s in fields):
            raise ValueError("Environments need identity, host, runtime, platform and image digest")
        name, host, runtime, platform, image = fields
        if name in environments or (host, runtime, platform) in tuples or len(image) != 64 or any(
            c not in "0123456789abcdef" for c in image
        ):
            raise ValueError("Duplicate or unpinned compatibility environment")
        environments[name] = record
        tuples.add((host, runtime, platform))
    all_trials = set()
    normalized = {}
    install_environment_counts = None
    checks_present = ("installed", "wrote", "read_after_restart", "diagnostic")
    for run_id, entry in per_run.items():
        if not isinstance(entry, dict):
            raise ValueError("Invalid run evidence")
        checks = {}
        for label, runs in (("install_smoke", entry.get("installs")), ("compat_matrix", entry.get("compatibility"))):
            if not isinstance(runs, list) or not runs:
                raise ValueError("Each run requires install and compatibility trials")
            measured_envs = []
            for trial in runs:
                if not isinstance(trial, dict):
                    raise ValueError("Invalid install trial")
                trial_id, env = trial.get("id"), trial.get("environment")
                if (not isinstance(trial_id, str) or not trial_id.strip() or trial_id in all_trials
                        or not isinstance(env, str) or env not in environments
                        or any(type(trial.get(key)) is not bool for key in checks_present)):
                    raise ValueError("Invalid or repeated install trial")
                failure_stage = trial.get("failure_stage")
                if not all(trial[key] for key in checks_present) and (
                    not isinstance(failure_stage, str) or not failure_stage.strip()
                ):
                    raise ValueError("A failed trial must report its failure stage")
                if (trial["wrote"] and not trial["installed"]) or (trial["read_after_restart"] and not trial["wrote"]):
                    raise ValueError("Install trial stages must occur in order")
                all_trials.add(trial_id)
                measured_envs.append(env)
            if label == "compat_matrix" and sorted(measured_envs) != sorted(environments):
                raise ValueError("Each compatibility combination needs one independent trial per run")
            if label == "install_smoke":
                if install_environment_counts is None:
                    install_environment_counts = sorted(measured_envs)
                elif install_environment_counts != sorted(measured_envs):
                    raise ValueError("The fixed install environment and trials per run must agree")
            checks[f"{label}_passed"] = sum(all(row[key] for key in checks_present) for row in runs)
            checks[f"{label}_total"] = len(runs)
        normalized[run_id] = checks
    return {
        "measurement_mode": "operator_signed_environment_matrix", "compat_scope": "frozen_target_environments",
        "harness_measured": False, "operator_verified": True, "signer_sha256": signer,
        "matrix_file_sha256": doc.get("_file_sha256"), "environment_evidence": payload,
        "install_environments": install_environment_counts, "per_run": normalized,
        **{key: sum(row[key] for row in normalized.values()) for key in next(iter(normalized.values()))},
    }


def read_install_matrices(paths, plugin_ids):
    matrices = {}
    if isinstance(paths, (str, Path)):
        paths = [paths]
    for path in paths or ():
        data = Path(path).read_bytes()
        doc = json.loads(data)
        if not isinstance(doc, dict):
            raise ValueError(f"{path}: install matrix must be an object")
        payload = doc.get("attestation", doc)
        target = payload.get("plugin_id") if isinstance(payload, dict) else None
        if not isinstance(target, str) or target not in plugin_ids or target in matrices:
            raise ValueError(f"{path}: unknown or repeated install matrix plugin_id")
        matrices[target] = {**doc, "_file_sha256": sha256(data).hexdigest()}
    return matrices
