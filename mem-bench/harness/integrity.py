"""Harness-held integrity primitives (v0.2.3).

* ``harness_secret()``      — per-installation secret held ONLY by the harness (env MEMBENCH_HARNESS_SECRET or a
                              0600 key file outside the repo / runs dir).  Plugins never receive it: the plugin env
                              allow-list drops it and the namespace jail does not mount the key file's directory.
* ``derive_key()``          — HMAC-derived purpose keys (ledger MAC chain, run manifest signature, opaque ids).
* ``RunManifest``           — R-05: signed hash-chain manifest over every reusable artefact of a plugin run
                              (answers, retrievals, snapshots, install checkpoint, ledger head) plus the run binding
                              (isolation mode, formal flag, budget, suite / price-table hashes).  resume/rejudge refuse
                              on any mismatch.
* ``verify_sealed_bundle()`` — R-08: sealed bundle check = core's ``scoring.sealed_manifest.verify_sealed_manifest``
                              plus harness placement / copy-detection policy (see SEALED_MANIFEST_INTERFACE.md).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import unicodedata
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

MANIFEST_NAME = "00_run_manifest.json"
MANIFEST_VERSION = "mb-run-manifest-v1"
SEALED_MANIFEST_NAME = "sealed_manifest.json"
SEALED_SECRET_ENV = "MEMBENCH_SEALED_SECRET"
HARNESS_SECRET_ENV = "MEMBENCH_HARNESS_SECRET"
HARNESS_KEY_FILE_ENV = "MEMBENCH_HARNESS_KEY_FILE"
SEALED_TEXT_OVERLAP_MAX = 0.20


class ManifestIntegrityError(ValueError):
    """resume/rejudge artefacts do not match the signed run manifest: the harness refuses to reuse them."""


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_path(p: Path) -> str:
    h = hashlib.sha256()
    with Path(p).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- harness secret
def default_key_file() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "mem-bench" / "harness_secret.key"


_SECRET_CACHE: Dict[str, bytes] = {}


def harness_secret() -> bytes:
    env = os.environ.get(HARNESS_SECRET_ENV)
    if env:
        return hashlib.sha256(env.encode("utf-8")).digest()
    path = Path(os.environ.get(HARNESS_KEY_FILE_ENV) or default_key_file())
    key = str(path)
    if key in _SECRET_CACHE:
        return _SECRET_CACHE[key]
    if path.exists():
        raw = path.read_bytes().strip()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        raw = secrets.token_hex(32).encode("ascii")
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
    secret = hashlib.sha256(raw).digest()
    _SECRET_CACHE[key] = secret
    return secret


def secret_locations() -> List[Path]:
    """Paths that hold harness-only secrets (never mounted into a plugin jail; checked by the canary)."""
    return [Path(os.environ.get(HARNESS_KEY_FILE_ENV) or default_key_file()).parent]


def derive_key(purpose: str, *parts: str) -> bytes:
    msg = "\x1f".join((purpose,) + tuple(str(p) for p in parts)).encode("utf-8")
    return hmac.new(harness_secret(), msg, hashlib.sha256).digest()


def mac_hex(key: bytes, data: bytes) -> str:
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def opaque_id(run_secret: bytes, kind: str, value: str, n: int = 16) -> str:
    """Per-run opaque identifier (R-04): HMAC(run_secret, kind|value), never reversible by the plugin."""
    return kind[:2] + "_" + mac_hex(run_secret, f"{kind}|{value}".encode("utf-8"))[:n]


# --------------------------------------------------------------------------- run manifest (R-05)
class RunManifest:
    """Signed hash-chain manifest of one plugin's run directory.

    ``binding`` is fixed when a fresh evaluation starts; ``artifacts`` maps relative path -> sha256 (or, for metering
    ledgers, ``ledger:<rows>:<head_mac>``).  ``chain`` is the running sha256 over the sorted entries and ``signature``
    an HMAC over the whole canonical body with a key derived from the harness secret and the plugin id.
    """

    def __init__(self, root: Path, plugin_id: str, binding: Dict[str, Any]) -> None:
        self.root = Path(root)
        self.plugin_id = plugin_id
        self.binding = dict(binding)
        self.artifacts: Dict[str, str] = {}

    @property
    def path(self) -> Path:
        return self.root / MANIFEST_NAME

    def _key(self) -> bytes:
        return derive_key("run-manifest", self.plugin_id)

    def _body(self) -> Dict[str, Any]:
        chain = "0" * 64
        entries = []
        for rel in sorted(self.artifacts):
            chain = sha256_bytes((chain + "|" + rel + "|" + self.artifacts[rel]).encode("utf-8"))
            entries.append({"path": rel, "digest": self.artifacts[rel], "chain": chain})
        return {"version": MANIFEST_VERSION, "plugin_id": self.plugin_id, "binding": self.binding,
                "artifacts": entries, "head": chain}

    def save(self) -> None:
        body = self._body()
        body["signature"] = mac_hex(self._key(), canonical_json(body))
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.root), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(body, fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def rel(self, p: Path) -> str:
        return Path(p).resolve().relative_to(self.root.resolve()).as_posix()

    def record_file(self, p: Path) -> None:
        self.artifacts[self.rel(p)] = sha256_path(p)
        self.save()

    def record_digest(self, p: Path, digest: str) -> None:
        self.artifacts[self.rel(p)] = digest
        self.save()

    def forget(self, p: Path) -> None:
        self.artifacts.pop(self.rel(p), None)
        self.save()

    def digest_of(self, p: Path) -> Optional[str]:
        return self.artifacts.get(self.rel(p))

    def verify_file(self, p: Path) -> None:
        """Refuse a reused artefact that is unlisted or differs from its signed digest."""
        want = self.digest_of(p)
        if want is None:
            raise ManifestIntegrityError(f"artefact {self.rel(p)} is not in the signed run manifest; refusing to reuse it")
        got = sha256_path(p)
        if got != want:
            raise ManifestIntegrityError(f"artefact {self.rel(p)} sha256 {got[:12]}… != manifest {want[:12]}…; refusing")

    @classmethod
    def load(cls, root: Path, plugin_id: str) -> "RunManifest":
        path = Path(root) / MANIFEST_NAME
        if not path.exists():
            raise ManifestIntegrityError(f"run manifest {path} missing: resume/rejudge refuses unsigned artefacts")
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ManifestIntegrityError(f"run manifest {path} unreadable: {exc}") from exc
        sig = body.pop("signature", None)
        m = cls(root, plugin_id, body.get("binding") or {})
        if body.get("plugin_id") != plugin_id or body.get("version") != MANIFEST_VERSION:
            raise ManifestIntegrityError(f"run manifest {path} is for plugin {body.get('plugin_id')!r}, not {plugin_id!r}")
        if not isinstance(sig, str) or not hmac.compare_digest(sig, mac_hex(m._key(), canonical_json(body))):
            raise ManifestIntegrityError(f"run manifest {path} signature invalid (not written by this harness key)")
        m.artifacts = {e["path"]: e["digest"] for e in body.get("artifacts", [])}
        if m._body()["head"] != body.get("head"):
            raise ManifestIntegrityError(f"run manifest {path} hash chain broken")
        return m

    def check_binding(self, current: Dict[str, Any]) -> None:
        diffs = sorted(k for k in set(self.binding) | set(current) if self.binding.get(k) != current.get(k))
        if diffs:
            detail = ", ".join(f"{k}: manifest={self.binding.get(k)!r} now={current.get(k)!r}" for k in diffs)
            raise ManifestIntegrityError(f"resume/rejudge run binding differs from the signed manifest ({detail}); refusing")


# --------------------------------------------------------------------------- sealed bundle (R-08)
_NORM_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def _norm_text(s: str) -> str:
    return _NORM_RE.sub("", unicodedata.normalize("NFKC", s or "").casefold())


def _suite_turn_texts(path: Path) -> List[str]:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(d, dict):
        return []
    return [_norm_text(str(t.get("text", ""))) for t in d.get("turns", []) if isinstance(t, dict) and t.get("text")]


def sign_sealed_manifest(body: Dict[str, Any], secret: str) -> Dict[str, Any]:
    """Producer helper (tests / generator): returns body + signature.

    v0.2.3 merge: delegates to ``scoring.sealed_manifest.sign_manifest`` — the ONE manifest format (exact key set
    ``suite_sha256, units, sealed, generator_version, signature``; ASCII canonical JSON; secret-strength checked)."""
    from scoring.sealed_manifest import sign_manifest
    b = {k: v for k, v in body.items() if k != "signature"}
    out = dict(b)
    out["signature"] = sign_manifest(b, secret)
    return out


_CORE_REASON_ALIASES = {
    "manifest_signature_invalid": "sealed manifest signature invalid",
    "manifest_not_sealed": "sealed_flag_not_true",
}


def verify_sealed_bundle(root: Path, public_datasets_root: Path,
                         extra_files: Iterable[Path] = ()) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Return (attestation, problems).  attestation is None unless every check passes.

    attestation = {"sealed_root", "generator_version", "suite_sha256", "files": {abs_path: sha256}}

    v0.2.3 merge (one verifier): the cryptographic manifest check — exact key set, ``sealed is True``, HMAC
    signature under a strength-checked ``MEMBENCH_SEALED_SECRET``, main-suite sha256 and every unit sha256 — is
    ``scoring.sealed_manifest.verify_sealed_manifest`` (core).  This function only adds the harness-side
    placement policy on top of it: bundle/unit/suite not inside the public ``datasets/`` tree, every data file the
    bundle exposes (``migrations/*.json``, ``audit/*.json``) listed, and copy / near-copy detection against the
    public suites.  ``extra_files``' first entry, when given, is the main suite (``--suite``); otherwise
    ``<root>/main_suite.json``.
    """
    from scoring.sealed_manifest import check_secret_strength, verify_sealed_manifest

    problems: List[str] = []
    root = Path(root).resolve()
    pub = Path(public_datasets_root).resolve()
    mpath = root / SEALED_MANIFEST_NAME
    secret = os.environ.get(SEALED_SECRET_ENV)
    if not secret:
        return None, [f"{SEALED_SECRET_ENV} not set: sealed manifest cannot be verified"]
    try:
        key = check_secret_strength(secret)
    except ValueError as exc:
        return None, [f"sealed_secret_rejected:{exc}"]
    if not mpath.exists():
        return None, [f"{SEALED_MANIFEST_NAME} missing in {root}"]
    extras = [Path(x) for x in extra_files if x]
    suite_path = extras[0].resolve() if extras else (root / "main_suite.json")
    ver = verify_sealed_manifest(mpath, suite_path=suite_path, bundle_root=root, key=key)
    if not ver.ok:
        reasons = [_CORE_REASON_ALIASES.get(r, r) for r in ver.reasons]
        return None, reasons
    man = ver.manifest or {}
    units = man.get("units") or {}
    files: Dict[str, str] = {str(suite_path.resolve()): str(man.get("suite_sha256"))}
    for rel, digest in units.items():
        files[str((root / str(rel)).resolve())] = str(digest)
    # placement policy: nothing attested may live in the public tree
    try:
        root.relative_to(pub)
        problems.append("sealed_root_inside_public_datasets")
    except ValueError:
        pass
    for p in files:
        try:
            Path(p).relative_to(pub)
            problems.append(f"unit_inside_public_datasets:{Path(p).name}")
        except ValueError:
            pass
    # every data file the bundle exposes must be listed
    for p in list(root.glob("migrations/*.json")) + list(root.glob("audit/*.json")) + extras:
        rp = Path(p).resolve()
        if str(rp) not in files and rp.is_file():
            try:
                rp.relative_to(root)
                problems.append(f"bundle_file_not_in_manifest:{rp.name}")
            except ValueError:
                pass
    # copy / near-copy detection against the public tree
    pub_shas = set()
    pub_texts: set = set()
    if pub.exists():
        for q in pub.rglob("*.json"):
            try:
                pub_shas.add(sha256_path(q))
            except OSError:
                continue
            pub_texts.update(_suite_turn_texts(q))
    for p, digest in files.items():
        if digest in pub_shas:
            problems.append(f"unit_identical_to_public_file:{Path(p).name}")
            continue
        texts = _suite_turn_texts(Path(p))
        if texts:
            overlap = sum(1 for t in texts if t in pub_texts) / len(texts)
            if overlap >= SEALED_TEXT_OVERLAP_MAX:
                problems.append(f"unit_overlaps_public_text:{Path(p).name}:{overlap:.0%}")
    if problems:
        return None, problems
    return {"sealed_root": str(root), "generator_version": man.get("generator_version"),
            "suite_sha256": man.get("suite_sha256"), "files": files}, []


def attested_sealed(attestation: Optional[Dict[str, Any]], path: Path) -> bool:
    """True only when ``path``'s current bytes are the ones the signed sealed manifest attests."""
    if not attestation:
        return False
    p = str(Path(path).resolve())
    want = attestation.get("files", {}).get(p)
    return bool(want) and Path(p).is_file() and sha256_path(Path(p)) == want
