"""Full-pipeline metering ledger, local resource accounting, and OpenAI-compatible HTTP proxy (D item)."""

from __future__ import annotations

import hmac
import ipaddress
import json
import math
import os
import secrets
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from harness import net as _net
from harness.integrity import canonical_json, mac_hex

# R-06 (v0.2.3): the model a plugin call is PRICED at is the harness-configured model for the endpoint kind of
# the adapter profile, never the client-declared ``model`` field.  Unknown endpoints / mismatching models are priced
# at the maximum table price for the same token counts.
DEFAULT_MODEL_PROFILE: Dict[str, str] = {
    "chat": "frozen-answer-model-v1",
    "embeddings": "frozen-embed-model-v1",
    "rerank": "frozen-rerank-model-v1",
}

# MH-F2: the only request targets a plugin may send through the metering proxy, in EVERY launch mode
# (Unix metering socket, loopback TCP for --adapter/--plugin-url/unjailed subprocess, non-formal smoke).
# The forwarded upstream path is derived from this frozen table plus the operator-configured base path;
# nothing from the client request-target is ever concatenated onto the upstream URL.
CANONICAL_MODEL_ENDPOINTS: Tuple[str, ...] = (
    "/v1/chat/completions",
    "/v1/embeddings",
    "/v1/rerank",
    "/v1/completions",
    "/v1/responses",
)
_ENDPOINT_TAILS: Dict[str, str] = {p: p[len("/v1"):] for p in CANONICAL_MODEL_ENDPOINTS}

def validate_upstream_base_url(url: str) -> str:
    """Validate and normalise the operator-configured plugin model upstream base URL (MH-F2).

    Returns the canonical base (lower-case scheme/host, no trailing slash) frozen by the proxy, or raises
    ValueError.  A path prefix such as ``/v1`` is REQUIRED: a pathless base used to turn a hostile request
    target (``.attacker.example/v1/chat/completions``) into a host-suffix URL that leaked the operator's
    Bearer key.  Userinfo, queries, fragments, backslashes, percent/encoded/traversal segments and
    whitespace/control characters are rejected instead of being normalised away."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Invalid plugin upstream base URL: empty")
    if url != url.strip() or any(ord(ch) < 0x20 or ord(ch) == 0x7f or ch.isspace() for ch in url):
        raise ValueError("Invalid plugin upstream base URL: whitespace or control character")
    if "\\" in url:
        raise ValueError("Invalid plugin upstream base URL: backslash is not allowed")
    try:
        info = urllib.parse.urlsplit(url)
        port = info.port  # raises ValueError on a malformed/out-of-range port
    except ValueError as exc:
        raise ValueError(f"Invalid plugin upstream base URL: {exc}") from exc
    if info.scheme.lower() not in ("http", "https") or not info.netloc or not info.hostname:
        raise ValueError("Invalid plugin upstream base URL: http(s) scheme and host are required")
    if info.username is not None or info.password is not None or "@" in info.netloc:
        raise ValueError("Invalid plugin upstream base URL: userinfo is not allowed")
    if info.query or info.fragment or "?" in url or "#" in url:
        raise ValueError("Invalid plugin upstream base URL: query and fragment are not allowed")
    host = info.hostname.lower()
    if not host or any(ch in host for ch in "%/\\@"):
        raise ValueError("Invalid plugin upstream base URL: invalid host")
    if ":" in host:
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise ValueError("Invalid plugin upstream base URL: invalid IPv6 literal") from exc
        host_ascii = host
    else:
        try:
            host_ascii = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("Invalid plugin upstream base URL: invalid host encoding") from exc
        labels = host_ascii.rstrip(".").split(".")
        if not labels or any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
                             or not all(c.isalnum() or c == "-" for c in label) for label in labels):
            raise ValueError("Invalid plugin upstream base URL: invalid host")
        host_ascii = host_ascii.rstrip(".")
    raw_path = info.path or ""
    if not raw_path or raw_path == "/":
        raise ValueError("Invalid plugin upstream base URL: a path prefix such as /v1 is required")
    if not raw_path.startswith("/") or raw_path.startswith("//"):
        raise ValueError("Invalid plugin upstream base URL: non-canonical path")
    if any(ch in raw_path for ch in "%\\@#?;") or any(ord(ch) < 0x20 or ord(ch) >= 0x7f or ch.isspace() for ch in raw_path):
        raise ValueError("Invalid plugin upstream base URL: non-canonical path")
    path = raw_path.rstrip("/")
    segments = path[1:].split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise ValueError("Invalid plugin upstream base URL: non-canonical path")
    netloc = f"[{host_ascii}]" if ":" in host_ascii else host_ascii
    if port is not None:
        netloc = f"{netloc}:{port}"
    canonical = urllib.parse.urlunsplit((info.scheme.lower(), netloc, "/" + "/".join(segments), "", ""))
    check = urllib.parse.urlsplit(canonical)
    if check.hostname != host_ascii or check.port != port or check.path != "/" + "/".join(segments):
        raise ValueError("Invalid plugin upstream base URL: canonicalisation changed the target")
    return canonical


LOCAL_RESOURCE_UNITS = ("cpu_core_hours", "ram_gb_hours", "gpu_hours", "storage_gb_months")


def validate_declared_resources(values):
    if values is None:
        return None
    keys = {unit + "_per_suite" for unit in LOCAL_RESOURCE_UNITS}
    if not isinstance(values, dict) or not values or set(values) - keys:
        raise ValueError("Expected per-suite CPU, RAM, GPU or storage resource quantities")
    if any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values.values()):
        raise ValueError("Declared resources must be finite non-negative numbers")
    return dict(values)


def _valid_receipt(amount, source):
    return (type(amount) in (float, int) and math.isfinite(amount) and amount >= 0
            and isinstance(source, str) and bool(source.strip()))


def endpoint_kind(path: str) -> Optional[str]:
    p = (path or "").split("?", 1)[0].rstrip("/")
    if p.endswith("/chat/completions") or p.endswith("/completions") or p.endswith("/responses"):
        return "chat"
    if p.endswith("/embeddings"):
        return "embeddings"
    if p.endswith("/rerank"):
        return "rerank"
    return None


def _model_matches(declared: Optional[str], configured: str) -> bool:
    """Upstream responses may carry a dated snapshot name ("gpt-4o-2024-08-06" for "gpt-4o")."""
    if not declared:
        return True
    return declared == configured or declared.startswith(configured + "-")


@dataclass
class MeteredCall:
    run_id: str
    fact_group_id: str
    stage: str  # init | incremental | maintenance | retrieve | answer | retry | decoy
    model: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    latency_ms: float
    converted_cost_cny: float
    actual_billed_cost_cny: Optional[float]
    suite_id: Optional[str] = None
    source: str = "unspecified"
    pricing: str = "table"
    requested_model: Optional[str] = None
    billing_source: Optional[str] = None
    call_id: Optional[str] = None
    provider_request_id: Optional[str] = None


def provider_request_id(headers, response):
    request_id = headers.get("X-Request-Id") or response.get("id")
    return request_id if isinstance(request_id, str) and 0 < len(request_id) <= 256 and request_id.strip() else None


class LedgerUnreadableError(RuntimeError):
    """The persisted metering ledger is missing or corrupt: D must be 未测, never cost 0 (H-05)."""


class MeteringLedger:
    """Tracks API calls + local compute/storage resources and converts strictly via frozen price table."""

    def __init__(self, price_table_path: Path, ledger_path: Optional[Path] = None, mac_key: Optional[bytes] = None) -> None:
        self.price_table = json.loads(price_table_path.read_text(encoding="utf-8"))
        self.calls: List[MeteredCall] = []
        self.fixed_init_costs: Dict[str, float] = {}
        self.local_resource_costs: Dict[str, float] = {}
        self.local_resource_rows: List[Dict[str, Any]] = []
        self.suite_markers: List[Dict[str, Any]] = []
        self._lock = threading.RLock()
        # v0.2.3 (R-02): HMAC chain over every persisted row with a key held only by the harness process.
        self.mac_key = mac_key
        self._head = "0" * 64
        self._row_count = 0
        self.unverifiable_rows: List[Dict[str, Any]] = []
        # v0.2.2 (H-03/H-05): optional append-only JSONL persistence.  Every row is fsync'ed as it is
        # recorded, so a crash never loses already-spent cost and resume/rejudge can rebuild cost.
        self.ledger_path: Optional[Path] = Path(ledger_path) if ledger_path is not None else None
        self._replaying = False

    # ------------------------------------------------------------------ persistence
    def _seal(self, row: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in row.items() if k not in ("prev", "mac")}
        if self.mac_key is None:
            return out
        out["prev"] = self._head
        out["mac"] = mac_hex(self.mac_key, canonical_json(out))
        return out

    def _persist(self, row: Dict[str, Any]) -> None:
        if self.ledger_path is None or self._replaying:
            return
        with self._lock:
            sealed = self._seal(row)
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger_path.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(sealed, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            if "mac" in sealed:
                self._head = sealed["mac"]
            self._row_count += 1

    def head(self) -> Tuple[int, str]:
        """(persisted row count, chain head MAC) — recorded in the signed run manifest (R-02/R-05)."""
        return self._row_count, self._head

    def mac_at(self, n: int) -> Optional[str]:
        return self._macs[n - 1] if 0 < n <= len(getattr(self, "_macs", [])) else None

    @classmethod
    def from_file(cls, price_table_path: Path, ledger_path: Path, mac_key: Optional[bytes] = None) -> "MeteringLedger":
        """Rebuild a ledger from its JSONL file; raises LedgerUnreadableError if missing/corrupt, or — when a MAC key
        is given — if any row is unsigned, re-ordered, edited, inserted or removed (R-02)."""
        led = cls(price_table_path, ledger_path=ledger_path, mac_key=mac_key)
        p = Path(ledger_path)
        if not p.exists():
            raise LedgerUnreadableError(f"metering ledger missing: {p}")
        led._replaying = True
        led._macs = []
        try:
            with p.open("r", encoding="utf-8") as fh:
                for ln, line in enumerate(fh, start=1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except Exception as exc:
                        raise LedgerUnreadableError(f"metering ledger {p} line {ln} unreadable: {exc}") from exc
                    if mac_key is not None:
                        body = {k: v for k, v in row.items() if k != "mac"}
                        if row.get("prev") != led._head or not isinstance(row.get("mac"), str) or \
                                not hmac.compare_digest(row["mac"], mac_hex(mac_key, canonical_json(body))):
                            raise LedgerUnreadableError(f"metering ledger {p} line {ln}: HMAC chain verification failed (tampered or foreign ledger)")
                        led._head = row["mac"]
                        led._macs.append(row["mac"])
                    led._row_count += 1
                    try:
                        led._apply_row({k: v for k, v in row.items() if k not in ("prev", "mac")})
                    except Exception as exc:
                        raise LedgerUnreadableError(f"metering ledger {p} line {ln} unreadable: {exc}") from exc
        finally:
            led._replaying = False
        return led

    def _apply_row(self, row: Dict[str, Any]) -> None:
        kind = row["kind"]
        if kind == "call":
            fields = {k: row[k] for k in MeteredCall.__dataclass_fields__ if k in row}
            # Older ledgers used this field for a discount estimate, without a receipt.
            if not fields.get("billing_source"):
                fields["actual_billed_cost_cny"] = None
            elif not _valid_receipt(fields.get("actual_billed_cost_cny"), fields["billing_source"]):
                raise ValueError("Invalid receipt amount or source in metering ledger")
            self.calls.append(MeteredCall(**fields))
        elif kind == "fixed":
            self.fixed_init_costs[row["run_id"]] = self.fixed_init_costs.get(row["run_id"], 0.0) + float(row["cost_cny"])
        elif kind == "local":
            self.local_resource_costs[row["run_id"]] = self.local_resource_costs.get(row["run_id"], 0.0) + float(row["cost_cny"])
            self.local_resource_rows.append(row)
        elif kind == "suite_complete":
            self.suite_markers.append(row)
        elif kind == "unverifiable":
            self.unverifiable_rows.append(row)
        else:
            raise ValueError(f"unknown ledger row kind {kind!r}")

    def drop_suite_rows(self, run_id: str, suite_id: str) -> None:
        """Remove every row of (run_id, suite_id) before that suite is re-executed (no double counting)."""
        if self.ledger_path is None or not self.ledger_path.exists():
            return
        kept: List[Dict[str, Any]] = []
        with self.ledger_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                row = json.loads(s)
                if row.get("run_id") == run_id and row.get("suite_id") == suite_id:
                    continue
                kept.append(row)
        tmp = self.ledger_path.with_suffix(".jsonl.tmp")
        with self._lock:
            self._head, self._row_count = "0" * 64, 0
            with tmp.open("w", encoding="utf-8", newline="\n") as fh:
                for row in kept:
                    sealed = self._seal(row)
                    fh.write(json.dumps(sealed, ensure_ascii=False) + "\n")
                    if "mac" in sealed:
                        self._head = sealed["mac"]
                    self._row_count += 1
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.ledger_path)
        # rebuild in-memory view
        with self._lock:
            self.calls = [c for c in self.calls if not (c.run_id == run_id and c.suite_id == suite_id)]
            self.local_resource_rows = [r for r in self.local_resource_rows if not (r.get("run_id") == run_id and r.get("suite_id") == suite_id)]
            self.local_resource_costs[run_id] = sum(float(r["cost_cny"]) for r in self.local_resource_rows if r.get("run_id") == run_id)
            self.suite_markers = [m for m in self.suite_markers if not (m.get("run_id") == run_id and m.get("suite_id") == suite_id)]
            self.unverifiable_rows = [m for m in self.unverifiable_rows if not (m.get("run_id") == run_id and m.get("suite_id") == suite_id)]

    def mark_suite_complete(self, run_id: str, suite_id: str, local_resources_source: str) -> None:
        row = {"kind": "suite_complete", "run_id": run_id, "suite_id": suite_id, "local_resources_source": local_resources_source}
        with self._lock:
            self.suite_markers.append(row)
        self._persist(row)

    def completed_suites(self, run_id: str) -> Dict[str, str]:
        return {m["suite_id"]: m.get("local_resources_source", "unknown") for m in self.suite_markers if m.get("run_id") == run_id}

    def compute_call_cost_cny(
        self,
        model: str,
        input_tokens: int,
        cached_input_tokens: int,
        output_tokens: int,
    ) -> float:
        spec = self.price_table["models"].get(model)
        if spec is None:  # R-06: unknown model => maximum table price, never the cheap default
            return self.max_table_cost_cny(input_tokens, cached_input_tokens, output_tokens)
        return self._spec_cost(spec, input_tokens, cached_input_tokens, output_tokens)

    def max_table_cost_cny(self, input_tokens: int, cached_input_tokens: int, output_tokens: int) -> float:
        return max(self._spec_cost(sp, input_tokens, cached_input_tokens, output_tokens)
                   for sp in self.price_table["models"].values())

    @staticmethod
    def _spec_cost(spec: Dict[str, Any], input_tokens: int, cached_input_tokens: int, output_tokens: int) -> float:
        if "per_1k_requests" in spec:
            return spec["per_1k_requests"] / 1000.0
        uncached = max(0, input_tokens - cached_input_tokens)
        return (
            (uncached / 1_000_000.0) * spec["input_per_1m_tokens"]
            + (cached_input_tokens / 1_000_000.0) * spec.get("cached_input_per_1m_tokens", spec["input_per_1m_tokens"])
            + (output_tokens / 1_000_000.0) * spec.get("output_per_1m_tokens", 0.0)
        )

    def record_call(
        self,
        run_id: str,
        fact_group_id: str,
        stage: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        latency_ms: float,
        cached_input_tokens: int = 0,
        discount_factor: float = 1.0,
        suite_id: Optional[str] = None,
        source: str = "unspecified",
        pricing: str = "table",
        requested_model: Optional[str] = None,
        actual_billed_cost_cny: Optional[float] = None,
        billing_source: Optional[str] = None,
        provider_request_id: Optional[str] = None,
    ) -> MeteredCall:
        if pricing.startswith("max_table"):
            converted = self.max_table_cost_cny(input_tokens, cached_input_tokens, output_tokens)
        else:
            converted = self.compute_call_cost_cny(model, input_tokens, cached_input_tokens, output_tokens)
        if (actual_billed_cost_cny is None) != (billing_source is None):
            raise ValueError("A billed CNY amount and its receipt reference must be supplied together")
        if actual_billed_cost_cny is not None and not _valid_receipt(actual_billed_cost_cny, billing_source):
            raise ValueError("Invalid billed CNY amount or receipt reference")
        # discount_factor is retained for source compatibility. A discount does not establish payment.
        entry = MeteredCall(
            run_id=run_id,
            fact_group_id=fact_group_id,
            stage=stage,
            model=model,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            converted_cost_cny=converted,
            actual_billed_cost_cny=actual_billed_cost_cny, billing_source=billing_source,
            suite_id=suite_id,
            source=source,
            pricing=pricing,
            requested_model=requested_model,
            call_id=secrets.token_hex(16) if provider_request_id else None,
            provider_request_id=provider_request_id,
        )
        with self._lock:
            self.calls.append(entry)
        row = {"kind": "call"}
        row.update(entry.__dict__)
        self._persist(row)
        return entry

    def record_unverifiable(self, run_id: str, reason: str, suite_id: Optional[str] = None, **detail: Any) -> None:
        """A plugin-side call the proxy could not meter (non-JSON/SSE body without usage, upstream failure without
        usage): D becomes 未测 for that run instead of silently costing 0 (H-19)."""
        row = {"kind": "unverifiable", "run_id": run_id, "suite_id": suite_id, "reason": reason}
        row.update(detail)
        with self._lock:
            self.unverifiable_rows.append(row)
        self._persist(row)

    def unverifiable_for(self, run_id: str) -> List[Dict[str, Any]]:
        return [r for r in self.unverifiable_rows if r.get("run_id") == run_id]

    def record_fixed_init_cost(self, run_id: str, cost_cny: float, suite_id: Optional[str] = None) -> None:
        with self._lock:
            self.fixed_init_costs[run_id] = self.fixed_init_costs.get(run_id, 0.0) + cost_cny
        self._persist({"kind": "fixed", "run_id": run_id, "suite_id": suite_id, "cost_cny": cost_cny})

    def record_local_resources(
        self,
        run_id: str,
        cpu_core_hours: float = 0.0,
        ram_gb_hours: float = 0.0,
        gpu_hours: float = 0.0,
        storage_gb_months: float = 0.0,
        suite_id: Optional[str] = None,
        source: str = "unspecified",
        quantity_sources: Optional[Dict[str, str]] = None,
        measurement_evidence: Optional[Dict[str, str]] = None,
    ) -> float:
        quantities = (cpu_core_hours, ram_gb_hours, gpu_hours, storage_gb_months)
        if any(type(v) not in (int, float) or not 0 <= v < float("inf") for v in quantities):
            raise ValueError("Local resource quantities must be finite non-negative numbers")
        lr = self.price_table["local_resources"]
        cost = (
            cpu_core_hours * lr["cpu_core_hour_cny"]
            + ram_gb_hours * lr["ram_gb_hour_cny"]
            + gpu_hours * lr["gpu_hour_cny"]
            + storage_gb_months * lr["storage_gb_month_cny"]
        )
        if not math.isfinite(cost):
            raise ValueError("Converted local resource cost exceeds the supported range")
        row = {"kind": "local", "run_id": run_id, "suite_id": suite_id, "source": source, "cost_cny": cost,
               "cpu_core_hours": cpu_core_hours, "ram_gb_hours": ram_gb_hours, "gpu_hours": gpu_hours,
               "storage_gb_months": storage_gb_months}
        if quantity_sources is not None:
            row["quantity_sources"] = dict(quantity_sources)
        if measurement_evidence is not None:
            row["measurement_evidence"] = dict(measurement_evidence)
        with self._lock:
            self.local_resource_costs[run_id] = self.local_resource_costs.get(run_id, 0.0) + cost
            self.local_resource_rows.append(row)
        self._persist(row)
        return cost

    def summarize_run(self, run_id: str) -> Dict[str, Any]:
        # MH-F1: EVERY metered call of the run is part of D, including plugin API spend booked while the
        # harness was running a decoy probe (stage="decoy").  R-04 excluded that stage entirely, which let a
        # plugin move model work into retrieve() and have 127 of 131 probe-slot calls vanish from D.
        # Decoy rows remain identifiable by stage and are disclosed via decoy_call_count / decoy_cost_cny;
        # decoy_cost_cny_excluded is kept for backward compatibility and is now always 0.0.
        run_calls = [c for c in self.calls if c.run_id == run_id]
        decoys = [c for c in run_calls if c.stage == "decoy"]
        latencies = sorted(c.latency_ms for c in run_calls)
        p50 = latencies[max(0, math.ceil(0.50 * len(latencies)) - 1)] if latencies else 0.0
        p95 = latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)] if latencies else 0.0

        by_stage: Dict[str, float] = {}
        by_group: Dict[str, float] = {}
        by_suite_group = {}
        retries = 0
        by_source: Dict[str, float] = {}
        by_pricing: Dict[str, int] = {}
        for c in run_calls:
            by_pricing[c.pricing] = by_pricing.get(c.pricing, 0) + 1
            by_source[c.source] = by_source.get(c.source, 0.0) + c.converted_cost_cny
            by_stage[c.stage] = by_stage.get(c.stage, 0.0) + c.converted_cost_cny
            by_group[c.fact_group_id] = by_group.get(c.fact_group_id, 0.0) + c.converted_cost_cny
            if c.stage != "init":
                unit = by_suite_group.setdefault(c.suite_id, {})
                unit[c.fact_group_id] = unit.get(c.fact_group_id, 0.0) + c.converted_cost_cny
            if c.stage == "retry":
                retries += 1

        local = 0.0
        for r in self.local_resource_rows:  # summed in row order: identical for the live and the replayed ledger
            if r.get("run_id") == run_id:
                local += float(r["cost_cny"])
        fixed = self.fixed_init_costs.get(run_id, 0.0) + local
        total_converted = fixed + sum(c.converted_cost_cny for c in run_calls)
        billed = [c.actual_billed_cost_cny for c in run_calls if c.actual_billed_cost_cny is not None]
        billed_api = sum(billed) if run_calls and len(billed) == len(run_calls) else None
        has_local_rows = any(row["run_id"] == run_id for row in self.local_resource_rows)
        total_actual = billed_api if not has_local_rows and run_id not in self.fixed_init_costs and not self.unverifiable_for(run_id) else None

        return {
            "run_id": run_id,
            "price_table_version": self.price_table["price_table_version"],
            "currency": self.price_table["currency"],
            "call_count": len(run_calls),
            "retry_count": retries,
            "input_tokens": sum(c.input_tokens for c in run_calls),
            "cached_input_tokens": sum(c.cached_input_tokens for c in run_calls),
            "output_tokens": sum(c.output_tokens for c in run_calls),
            "latency_p50_ms": round(p50, 2),
            "latency_p95_ms": round(p95, 2),
            "local_resource_quantities": {unit: sum(r.get(unit, 0.0) for r in self.local_resource_rows if r.get("run_id") == run_id) for unit in LOCAL_RESOURCE_UNITS},
            "fixed_and_local_cost_cny": fixed,
            "converted_total_cost_cny": total_converted,
            "actual_billed_cost_cny": total_actual,
            "billing": {"currency": "CNY", "scope": "run_including_fixed_and_local",
                        "status": "documented" if total_actual is not None else "unavailable",
                        "calls_with_receipts": len(billed), "calls_in_scope": len(run_calls),
                        "documented_api_subtotal_cny": sum(billed) if billed else None},
            "cost_by_stage": by_stage,
            "variable_cost_by_group": by_group,
            "variable_cost_by_suite_group": by_suite_group,
            "cost_by_source": by_source,
            "calls_by_pricing": by_pricing,
            "decoy_call_count": len(decoys),
            "decoy_cost_cny": sum(c.converted_cost_cny for c in decoys),
            "decoy_cost_cny_excluded": 0.0,
            "decoy_cost_accounting": "included_in_run_cost",
            "unverifiable_calls": len(self.unverifiable_for(run_id)),
        }


def checked_usage(usage, kind):
    if not isinstance(usage, dict):
        raise ValueError("response_without_usage")
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    output = usage.get("completion_tokens", usage.get("output_tokens", 0 if kind != "chat" else None))
    details = usage.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", 0) if isinstance(details, dict) else None
    if any(type(n) is not int or n < 0 for n in (prompt, output, cached)) or cached > prompt:
        raise ValueError("invalid_upstream_usage")
    return prompt, cached, output


def checked_response(kind, path, body, request):
    if not isinstance(body, dict):
        return False
    if kind == "embeddings":
        data = body.get("data")
        inputs = request.get("input")
        expected = len(inputs) if isinstance(inputs, list) and inputs and not isinstance(inputs[0], int) else 1
        if not isinstance(data, list) or not data or len(data) != expected:
            return False
        dimensions = set()
        for i, row in enumerate(data):
            vector = row.get("embedding") if isinstance(row, dict) else None
            if not isinstance(vector, list) or not vector or not all(
                type(n) in (int, float) and math.isfinite(n) for n in vector
            ) or row.get("index", i) != i:
                return False
            dimensions.add(len(vector))
        return len(dimensions) == 1
    if kind == "chat":
        if path.rstrip("/").endswith("/responses"):
            return isinstance(body.get("output"), list) and bool(body["output"])
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            return False
        choice = choices[0]
        message = choice.get("message", choice.get("delta", {}))
        return (isinstance(choice.get("text"), str) or isinstance(message, dict) and
                (isinstance(message.get("content"), str) or bool(message.get("tool_calls"))))
    if kind == "rerank":
        return isinstance(body.get("results", body.get("data")), list)
    return True


class LocalMeteringHTTPProxy:
    """OpenAI-compatible HTTP metering proxy.
    Supports both offline deterministic mock mode (upstream_base_url=None)
    and real upstream forwarding (upstream_base_url='https://api.openai.com/v1', i.e. a base URL WITH a path prefix).
    MH-F2: the upstream base is validated/frozen in __init__; request targets must be one of the five canonical
    /v1 endpoints in every launch mode and the forwarded URL is rebuilt from urlsplit components with the
    configured host/port asserted unchanged.  A pathless upstream base is rejected.
    """

    def __init__(
        self,
        ledger: MeteringLedger,
        host: str = "127.0.0.1",
        port: int = 0,
        upstream_base_url: Optional[str] = None,
        upstream_api_key: Optional[str] = None,
        require_token: bool = False,
        model_profile: Optional[Dict[str, str]] = None,
        upstream_models: Optional[Dict[str, str]] = None,
    ) -> None:
        self.ledger = ledger
        self.model_profile: Dict[str, str] = dict(model_profile or DEFAULT_MODEL_PROFILE)
        unknown = [m for m in self.model_profile.values() if m not in ledger.price_table["models"]]
        if unknown:
            raise ValueError(f"model profile names models missing from the frozen price table: {unknown}")
        # v0.2.2 (H-03): per-run bearer tokens.  With require_token=True attribution (run_id, stage,
        # suite, target ledger) comes ONLY from the harness-issued token, never from client headers,
        # and requests without a valid token are rejected (401) instead of silently going unbooked.
        self.upstream_models = dict(upstream_models or {})
        self.require_token = require_token
        self._tokens: Dict[str, Dict[str, Any]] = {}
        self.upstream_base_url: Optional[str] = None
        self._upstream_scheme: Optional[str] = None
        self._upstream_netloc: Optional[str] = None
        self._upstream_host: Optional[str] = None
        self._upstream_port: Optional[int] = None
        self._upstream_base_path: Optional[str] = None
        self._upstream_strip_v1 = False
        if upstream_base_url:
            canonical = validate_upstream_base_url(upstream_base_url)
            info = urllib.parse.urlsplit(canonical)
            self.upstream_base_url = canonical
            self._upstream_scheme = info.scheme
            self._upstream_netloc = info.netloc
            self._upstream_host = (info.hostname or "").rstrip(".")
            self._upstream_port = info.port
            self._upstream_base_path = info.path.rstrip("/")
            self._upstream_strip_v1 = self._upstream_base_path.endswith("/v1")
        self.upstream_api_key = upstream_api_key
        self._server = ThreadingHTTPServer((host, port), self._make_handler())
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _forward_url(self, request_path: str) -> str:
        """MH-F2: rebuild the upstream URL from frozen components; never string-concatenate the client target."""
        if (self.upstream_base_url is None or self._upstream_scheme is None or self._upstream_netloc is None
                or self._upstream_base_path is None or self._upstream_host is None):
            raise ValueError("upstream is not configured")
        if request_path not in _ENDPOINT_TAILS:
            raise ValueError("unregistered model endpoint")
        tail = _ENDPOINT_TAILS[request_path] if self._upstream_strip_v1 else request_path
        path = self._upstream_base_path + tail
        target = urllib.parse.urlunsplit((self._upstream_scheme, self._upstream_netloc, path, "", ""))
        final = urllib.parse.urlsplit(target)
        if (final.scheme != self._upstream_scheme or (final.hostname or "").rstrip(".") != self._upstream_host
                or final.port != self._upstream_port or final.path != path or final.query or final.fragment
                or final.username is not None or final.password is not None):
            raise ValueError("upstream target invariant violated")
        return target

    def issue_token(self, run_id: str, stage: str = "plugin", group_id: str = "shared",
                    suite_id: Optional[str] = None, ledger: Optional[MeteringLedger] = None) -> str:
        tok = "mbt_" + secrets.token_hex(16)
        self._tokens[tok] = {"run_id": run_id, "stage": stage, "group_id": group_id, "suite_id": suite_id,
                             "ledger": ledger or self.ledger, "model_profile": dict(self.model_profile)}
        return tok

    def update_token(self, token: str, **ctx: Any) -> None:
        self._tokens[token].update(ctx)

    def revoke_token(self, token: str) -> None:
        self._tokens.pop(token, None)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        default_ledger = self.ledger
        upstream = self.upstream_base_url
        api_key = self.upstream_api_key
        tokens = self._tokens
        proxy_self = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _reply(self, code: int, raw: bytes, ctype: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                t0 = time.monotonic()
                # MH-F2: exact canonical request-target allowlist in EVERY mode (Unix metering socket, loopback
                # TCP for --adapter/--plugin-url/unjailed subprocess, smoke runs).  Anything else - relative
                # targets such as '.attacker.example/v1/chat/completions', '//host/...', absolute-form URLs,
                # targets with userinfo '@', backslashes, fragments, query strings or percent-encodings - is
                # rejected before any upstream connection or ledger row is made.
                if self.path not in _ENDPOINT_TAILS:
                    self._reply(404, b'{"error":"unregistered model endpoint"}')
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                except (TypeError, ValueError):
                    self._reply(400, b'{"error":"invalid Content-Length"}')
                    return
                if length < 0 or length > 32 * 1024 * 1024:
                    self._reply(413, b'{"error":"request body too large"}')
                    return
                raw_body = self.rfile.read(length)
                auth = self.headers.get("Authorization", "")
                tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                ctx = tokens.get(tok)
                if ctx is None and proxy_self.require_token:
                    self._reply(401, b'{"error":"missing or invalid metering token"}')
                    return
                try:
                    body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                    if not isinstance(body, dict):
                        raise ValueError("body is not a JSON object")
                except Exception:
                    self._reply(400, b'{"error":"metering proxy accepts JSON request bodies only"}')
                    return
                if ctx is not None:
                    run_id, group_id, stage = ctx["run_id"], ctx["group_id"], ctx["stage"]
                    suite_id, ledger = ctx.get("suite_id"), ctx["ledger"]
                    profile = ctx.get("model_profile") or proxy_self.model_profile
                else:
                    run_id = self.headers.get("X-Bench-Run-Id", "default")
                    group_id = self.headers.get("X-Bench-Group-Id", "shared")
                    stage = self.headers.get("X-Bench-Stage", "answer")
                    suite_id, ledger = None, default_ledger
                    profile = proxy_self.model_profile
                # R-06: price by the harness-configured model of this endpoint kind, never the client's `model`.
                kind = endpoint_kind(self.path)
                requested = body.get("model")
                configured = profile.get(kind) if kind else None
                if configured is None:
                    pricing = "max_table_unknown_endpoint"
                elif requested is not None and requested != configured:
                    pricing = "max_table_model_mismatch"
                else:
                    pricing = "table"
                model = configured or str(requested or "unknown")
                deployment = proxy_self.upstream_models.get(kind, configured)
                if configured is not None:
                    body["model"] = deployment  # the upstream serves exactly the priced model

                upstream_call_id = None
                if upstream:
                    headers = {"Content-Type": "application/json"}
                    if api_key:
                        headers["Authorization"] = f"Bearer {api_key}"
                    fwd = json.dumps(body, ensure_ascii=False).encode("utf-8")
                    try:
                        target_url = proxy_self._forward_url(self.path)
                    except ValueError:
                        self._reply(404, b'{"error":"unregistered model endpoint"}')
                        return
                    req = urllib.request.Request(target_url, data=fwd, headers=headers, method="POST")
                    ctype = "application/json"
                    response_headers = {}
                    try:
                        with _net.urlopen(req, timeout=60) as up_resp:
                            resp_raw = up_resp.read()
                            status_code = up_resp.status
                            response_headers = up_resp.headers
                            ctype = response_headers.get("Content-Type", ctype)
                    except urllib.error.HTTPError as e:
                        response_headers = e.headers or {}
                        resp_raw = e.read()
                        status_code = e.code
                    except Exception as exc:
                        ledger.record_unverifiable(run_id, f"upstream_unreachable:{type(exc).__name__}", suite_id=suite_id)
                        self._reply(502, b'{"error":"upstream unreachable"}')
                        return
                    usage, resp_model, valid_body = None, None, False
                    try:
                        if "text/event-stream" in ctype:
                            events = [json.loads(line[5:].strip()) for line in resp_raw.decode().splitlines()
                                      if line.startswith("data:") and line[5:].strip() not in ("", "[DONE]")]
                        else:
                            events = [json.loads(resp_raw)]
                        for event in events:
                            if not isinstance(event, dict):
                                continue
                            if event.get('mem_bench_simulated'):
                                raise ValueError('simulated_upstream_response')
                            valid_body |= checked_response(kind, self.path, event, body)
                            upstream_call_id = provider_request_id(response_headers, event) or upstream_call_id
                            usage = event.get("usage") or usage
                            resp_model = event.get("model") or resp_model
                        in_toks, cached_toks, out_toks = checked_usage(usage, kind)
                        if status_code < 400 and not valid_body:
                            raise ValueError("response_schema_mismatch")
                    except (UnicodeError, TypeError, ValueError) as exc:
                        ledger.record_unverifiable(run_id, str(exc)[:100], suite_id=suite_id, status=status_code, path=self.path)
                        if status_code >= 400:
                            self._reply(status_code, resp_raw, ctype)
                        else:
                            self._reply(502, b'{"error":"invalid upstream result or usage"}')
                        return
                    if configured is not None and not _model_matches(resp_model, deployment):
                        pricing = "max_table_response_model_mismatch"
                else:
                    ledger.record_unverifiable(run_id, "simulated_model_no_upstream", suite_id=suite_id, path=self.path)
                    if proxy_self.require_token or kind != "chat":
                        self._reply(503, b'{"error":"plugin model upstream is not configured"}')
                        return
                    status_code = 200
                    ctype = "application/json"
                    prompt_text = json.dumps(body.get("messages", body.get("input", "")), ensure_ascii=False)
                    in_toks = max(1, len(prompt_text) // 2)
                    cached_toks = 0
                    out_text = f"metered_ok:{model}"
                    out_toks = max(1, len(out_text) // 2) if kind == "chat" else 0
                    resp_obj = {
                        "id": "metered-proxy-resp", "mem_bench_simulated": True,
                        "model": model,
                        "choices": [{"message": {"role": "assistant", "content": out_text}}],
                        "usage": {
                            "prompt_tokens": in_toks,
                            "completion_tokens": out_toks,
                            "prompt_tokens_details": {"cached_tokens": cached_toks},
                        },
                    }
                    resp_raw = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")

                latency_ms = (time.monotonic() - t0) * 1000.0
                ledger.record_call(run_id, group_id, stage if status_code < 400 else "retry", model, in_toks, out_toks,
                                   latency_ms, cached_toks, suite_id=suite_id,
                                   source=("metering_proxy_token" if ctx is not None else "metering_proxy_header"),
                                   pricing=pricing, requested_model=requested, provider_request_id=upstream_call_id)
                self._reply(status_code, resp_raw, ctype)

        return Handler

    def validate_upstream(self):
        """Probe both model protocols with public input, separately from the workload."""
        try:
            canonical = validate_upstream_base_url(self.upstream_base_url or "")
        except ValueError:
            self._server.server_close()
            raise
        if canonical != self.upstream_base_url:
            self._server.server_close()
            raise ValueError("Invalid plugin upstream base URL")
        if not {"chat","embeddings"} <= self.model_profile.keys():
            self._server.server_close()
            raise ValueError("Formal model profile requires chat and embeddings")
        url = self.start()
        token = self.issue_token("preflight")
        try:
            for kind, endpoint, payload in (("chat", "chat/completions", {"messages": [{"role": "user", "content": "ping"}]}),
                                           ("embeddings", "embeddings", {"input": ["ping"]})):
                req = urllib.request.Request(url + "/v1/" + endpoint, data=json.dumps(dict(payload, model=self.model_profile[kind])).encode(),
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + token}, method="POST")
                with _net.urlopen(req, timeout=65) as resp:
                    resp.read()
            if self.ledger.unverifiable_for("preflight"):
                raise ValueError("Plugin model preflight usage unavailable")
        finally:
            self.stop()

    def start(self, unix_path=None) -> str:
        try:
            if unix_path is not None:
                self._unix = socketserver.ThreadingUnixStreamServer(str(unix_path), self._make_handler())
                self._unix_thread = threading.Thread(target=self._unix.serve_forever, daemon=True)
                self._unix_thread.start()
            self._thread.start()
        except OSError:
            self.stop()
            raise
        return f"http://127.0.0.1:{self.port}"

    def stop(self) -> None:
        if hasattr(self, "_unix"):
            if self._unix_thread.is_alive():
                self._unix.shutdown()
                self._unix_thread.join()
            self._unix.server_close()
            Path(self._unix.server_address).unlink(missing_ok=True)
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join()
        self._server.server_close()
