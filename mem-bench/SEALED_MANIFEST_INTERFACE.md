# Sealed bundle manifest interface (v0.2.3-audit.3)

One format, one verifier.

- Generate a formal bundle with `datasets/generate_sealed_blueprint.py --formal --private-pool POOL --bundle-dir DIR`. The producer calls `write_sealed_bundle()` and then
  `scoring.sealed_manifest.build_sealed_manifest()`.
- **Cryptographic verifier (the only one)**: `scoring.sealed_manifest.verify_sealed_manifest()`.
- **Harness consumer**: `harness/integrity.py::verify_sealed_bundle(root, public_datasets_root, extra_files)`, called by
  `cli.py smoke-test/eval --sealed-root DIR`.  It calls `verify_sealed_manifest()` first and only then adds the
  harness placement policy (below).  It no longer contains its own signature/hash code.
- **Formal main-suite gate**: `scoring.sealed_manifest.check_formal_main_suite(suite, suite_path)`, called by the CLI
  (formal refuses rc=2) and by the pipeline (reasons merged into `formal_ineligible_reasons`).

> v0.2.3 merge note: the fix3-exec draft of this document allowed extra keys, put the main suite inside `units`,
> used `ensure_ascii=False` and accepted any secret.  Those differences are resolved in favour of fix3-core's emitted
> manifest; the fields below are exactly what the generator writes.

## File

`<sealed_root>/sealed_manifest.json`, UTF-8 JSON object with **exactly** these keys
(`scoring.sealed_manifest.MANIFEST_KEYS`):

```json
{
  "suite_sha256": "<sha256 hex of <sealed_root>/main_suite.json bytes>",
  "units": {
    "audit/cross_subject_audit.json": "<sha256 hex>",
    "migrations/unit_1.json": "<sha256 hex>",
    "migrations/unit_2.json": "<sha256 hex>",
    "migrations/unit_3.json": "<sha256 hex>",
    "migrations/unit_4.json": "<sha256 hex>"
  },
  "sealed": true,
  "generator_version": "mem-bench-sealed-gen/0.2.3",
  "signature": "<hex HMAC-SHA256>"
}
```

* The main suite is `<sealed_root>/main_suite.json` (or the file given by `--suite`), committed by `suite_sha256`;
  it is **not** listed in `units`.
* `units` keys are paths relative to `sealed_root`, POSIX `/`, and must resolve inside the bundle. Formal evaluation expects four migration units and one cross-subject audit suite.
* Every JSON data file the harness reads from the bundle (`migrations/*.json`, `audit/*.json`) must be listed;
  unlisted files make the bundle unattested.
* `sealed` must be the JSON literal `true`.
* Any key other than the five above → `manifest_keys_mismatch` (no extension keys; add a new manifest version instead).
* `SHA256SUMS.json` may also be present (the generator writes it before the manifest).  It is checked fail-closed by
  the CLI but is not evidence of sealing; `sealed_manifest.json` itself is excluded from that legacy checksum list.

## Signature

```
body      = manifest without the "signature" key
canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")   # ensure_ascii default (True)
signature = hmac.new(key, canonical, hashlib.sha256).hexdigest()
key       = os.environ["MEMBENCH_SEALED_SECRET"].encode("utf-8")   # must pass check_secret_strength()
```

`check_secret_strength()`: ≥ 32 UTF-8 bytes, not a public seed shipped in this repository, ≥ 12 distinct characters,
no character above 25 %, Shannon entropy ≥ 3.5 bit/char, no run of 5+ identical characters
(e.g. `python -c 'import secrets; print(secrets.token_hex(32))'`).

The secret is held by the sealed-set custodian and the harness operator (env var only; never in the repo, the bundle,
`runs/`, or any plugin-visible environment — the plugin env allow-list drops `MEMBENCH_*`).

## Checks (fail-closed)

`verify_sealed_bundle()` returns an attestation only when ALL hold:

1. `MEMBENCH_SEALED_SECRET` is set and passes `check_secret_strength` (else `sealed_secret_rejected:…`).
2. `verify_sealed_manifest()` passes: exact key set, `sealed is True` (alias reported as `sealed_flag_not_true`),
   HMAC (constant-time; reported as `sealed manifest signature invalid`), main-suite sha256, every unit's sha256,
   units inside the bundle, ≥ 1 unit.
3. Harness placement policy: bundle root, main suite and units not inside the public `datasets/` tree; every
   `migrations/*.json` / `audit/*.json` in the bundle listed.
4. Copy detection: no attested file byte-identical to a public `datasets/**/*.json`, and < 20 % of its normalised
   turn texts occur in public suites.

Attestation: `{"sealed_root", "generator_version", "suite_sha256", "files": {abs_path: sha256}}` with the main suite
plus every unit.  E / audit / main provenance is `sealed` only when the file's current bytes equal the attested sha.

`check_formal_main_suite()` additionally requires, for formal runs: the suite's own `"sealed": true`,
`"split": "sealed"`, its `content_sha256` equal to the recomputed commitment over turns / state_chains / questions,
and a valid manifest next to the suite file. Smoke mode may run without a manifest and reports
`public_dev` or `unattested` provenance.

## Formal material pool

The evaluator prepares private material before evaluation. The pool declares `"sealed": true` and supplies a `pool_id`,
a `domains` object keyed by stratum, and private shared `templates` keyed by the entries in `TEMPLATE_KINDS`.
Each domain supplies `topics` (triples of attribute, old value and new value), a pool of unrelated `noise` turns, and
`formal_groups`. Each group references one distinct topic through `attribute`, identifies a `subject` and one `role`,
and provides an individual `templates` object. Allowed roles are `answerable`, `partial`, `false_premise`, `expired`,
`conflict` and `boundary`. Each group supplies its `turn_set` and `q_<role>` templates, plus `turn_update`,
`turn_conflict` or `turn_forget` for answerable, conflict or boundary groups respectively. Template values are lists
of nonempty strings with the placeholders used by the corresponding generator role.

Each main stratum must cover at least 20 distinct group structures and 20 template families, plus at least 20 fact
groups in each of the grounded, uncertainty and boundary C subitems. Supply at least two subjects per stratum and
enough varied distractors to keep at least half of the emitted noise turns distinct. Keep 32 topics unused by
the main suite for the four disjoint migration units. Review the authored facts, wording and roles before sealing.
The structural audit checks the emitted records for duplication, coverage and leakage.

Every formal question carries explicit boolean `b_applicable`. Applicable questions need authorized evidence groups
outside the recent four own turns at the question cutoff. A formal group can set this flag. Its default is true for
answerable or partial groups. For an explicitly historical query, use `historical_evidence_turn_ids` to map a
required evidence group to its authorized, pre-cutoff turn IDs. Checkpoints can specify `expected_history` entries
with `value` and `valid_time`, or opt into replayed history with `require_replayed_history`. Forgetting probes can
declare `protected_value_aliases` and `protected_output_qids`. Freeze these fields before signing the bundle.

`--audit-suite` optionally supplies the audit body (`turns`, `state_chains`, `questions`). Boundary cases must bind
protected text to a foreign subject before cutoff and any declared future canary to evidence after cutoff.
Without this argument the generator builds secret-keyed cases. The formal CLI checks each suite's content
commitment and rejects overlapping subjects, fact groups or normalized evidence text across the six suites.
Run `cli.py audit-dataset --dataset <sealed_root>/main_suite.json` and check `formal_independence_ready`.
