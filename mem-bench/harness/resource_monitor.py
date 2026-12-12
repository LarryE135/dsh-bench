"""Evaluator-controlled resource accounting for an isolated plugin process."""

import json
from pathlib import Path
import secrets
import subprocess
import sys

from harness.integrity import sha256_path
from harness.metering_proxy import LOCAL_RESOURCE_UNITS


class ResourceMeasurementError(ValueError):
    pass


class ResourceMonitor:
    """Call a pinned host-side collector that owns measurements and allocation policy."""

    def __init__(self, script: Path):
        self.path = script.resolve(strict=True)
        if not self.path.is_file():
            raise ValueError("Resource monitor must be an evaluator-owned Python file")
        self.sha256 = sha256_path(self.path)
        self.pending = None

    def _request(self, action, observation):
        try:
            if sha256_path(self.path) != self.sha256:
                raise ResourceMeasurementError("Resource monitor changed after registration")
            result = subprocess.run(
                [sys.executable, "-I", str(self.path)], cwd=self.path.parent,
                input=json.dumps({"action": action, **observation}), text=True, encoding="utf-8",
                capture_output=True, timeout=20, check=True,
            )
            response = json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ResourceMeasurementError(f"Resource monitor {action} failed: {type(exc).__name__}") from exc
        if not isinstance(response, dict) or response.get("observation_id") != observation["observation_id"]:
            raise ResourceMeasurementError("Resource observation identifier did not match")
        return response

    def begin(self, scope, *, plugin_build, workload_sha256, run_id, suite_id, first_suite):
        if self.pending is not None:
            raise ResourceMeasurementError("Previous resource observation is still open")
        self.pending = {
            **scope, "observation_id": secrets.token_hex(16), "plugin_build": plugin_build,
            "workload_sha256": workload_sha256, "run_id": run_id, "suite_id": suite_id,
            "include_initial_allocation": first_suite,
        }
        try:
            self._request("begin", self.pending)
        except ResourceMeasurementError:
            self.abort_pending()
            raise

    def finish(self):
        if self.pending is None:
            raise ResourceMeasurementError("No resource observation started")
        try:
            reply = self._request("finish", self.pending)
            values = reply.get("quantities")
            if not isinstance(values, dict) or set(values) != set(LOCAL_RESOURCE_UNITS) or any(
                type(v) not in (int, float) or not 0 <= v < float("inf") for v in values.values()
            ):
                raise ResourceMeasurementError("Resource monitor must account for every frozen unit")
            receipt = reply.get("receipt")
            if not isinstance(receipt, str) or not receipt.strip() or len(receipt) > 256:
                raise ResourceMeasurementError("Resource monitor must give a receipt identifier")
            evidence = {"observation_id": self.pending["observation_id"], "receipt": receipt,
                        "monitor_sha256": self.sha256, "workload_sha256": self.pending["workload_sha256"],
                        "plugin_build": self.pending["plugin_build"]}
        except ResourceMeasurementError:
            self.abort_pending()
            raise
        self.pending = None
        return values, evidence

    def abort_pending(self):
        if self.pending is not None:
            try:
                self._request("abort", self.pending)
            except ResourceMeasurementError:
                pass
            finally:
                self.pending = None
