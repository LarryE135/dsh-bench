"""Verify the native service files that live outside each capture directory."""
from hashlib import sha256
import json
from pathlib import Path


def verify_native(root, folder, plugin):
    if plugin not in ("hindsight", "openviking"):
        return {}
    proofs = {}
    instances = sorted((folder / "instances").glob("p*"))
    if not instances:
        raise ValueError("Missing native instance")
    for instance in instances:
        start = json.loads((instance / "start.json").read_bytes())
        health = json.loads((instance / "health.json").read_bytes())
        base = root / "engine-probes" / plugin / f"r2-{folder.name}-{instance.name}"
        if base.resolve() != base or Path(start["loc"]) != base:
            raise ValueError("Wrong native receipt directory")
        files = {}

        def load(name):
            path = base / name
            if path.resolve() != path:
                raise ValueError("Unexpected native receipt path")
            data = path.read_bytes()
            files[name] = sha256(data).hexdigest()
            return json.loads(data)

        config, result = load("configuration.json"), load("result.json")
        if config["version"] != start["version"] or config["script"] != sha256(
                (root / "run_r2_engine.sh").read_bytes()).hexdigest():
            raise ValueError("Native runtime mismatch")
        receipts = health["receipts"]
        if result["findings"] != dict(requests=len(receipts), receipts=receipts):
            raise ValueError("Mismatched native receipt manifest")
        expected = {f"{i:03d}-api-{i}.json" for i in range(1, len(receipts) + 1)}
        if set(receipts) != expected or {f.name for f in base.glob("*-api-*.json")} != expected:
            raise ValueError("Incomplete or unexpected native API sequence")
        for name in sorted(expected):
            record = load(name)
            if files[name] != receipts[name] or not 200 <= record["status"] < 300:
                raise ValueError("Unverified native API response")
        proofs[instance.name] = files
    return proofs
