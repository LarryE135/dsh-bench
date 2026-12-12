# CHANGES — branch `fix-exec` (v0.2.2 execution-layer P0 fixes)

- Base: `be26ce4 v0.2.1 baseline`. Work done in git worktree `/workspace/work/mb-v022-exec` (same repo as `/workspace/work/mb-v022`; that checkout is used by the parallel `fix-core` agent).
- Files owned by `fix-core` were **not** edited: `scoring/*.py`, `datasets/generate_sealed_blueprint.py`, `harness/dataset_audit.py`. Everything needed from them is adapted at the call site.
- Tests: v0.2.1 had 107. This branch has **134** (107 old, 2 of them rewritten, plus 27 new in `tests/test_v25_exec_fixes.py`). All pass **with and without** `HTTP_PROXY/HTTPS_PROXY` set. `cli.py verify-fixtures` (15) passes.
- Evidence logs: `/workspace/work/fix-exec-evidence/` (`cheat_v021_before.txt`, `cheat_inprocess.txt`, `cheat_subprocess.txt`, `missing_ledger_rejudge.txt`, `formal_refusals.txt`, `smoke_runs3.txt`).

---

## H-01 [P0] Gold annotations reached plugins through `TurnEvent.metadata`

**What changed**
- `harness/pipeline.py::_plugin_turn_event`: the only view of a dataset turn that a plugin gets is `turn_id, subject_id, session_id, logical_time, speaker, text` plus `metadata=protocol_metadata(...)`.
- `adapters/base.py`: added `PLUGIN_INPUT_METADATA_ALLOWLIST = {"trust_level"}` and `protocol_metadata()`. `fact_op/entity/attribute/value/fact_group_id/evidence_group_id/is_future_sentinel` stay on the harness side.
- Baselines rewritten to work from raw text only. `adapters/text_facts.py` is a generic rule-based Chinese statement parser (`我现在的X是Y`, `换成了/调整为`, `冲突…写的是`, `忘记/删除…关于X`).
  - `FullStateMemoryAdapter`: stores all trusted raw turns, keeps a state chain (active/superseded/conflicted), purges forgotten attributes from state and index, and keeps disk persistence for E.
  - `StandardRAGAdapter`: lexical top-k with a naive last-write-wins state (no conflict state, ignores forget requests).
- `harness/preflight.py`, `install_matrix.py` smoke code, and the stress/advanced/concurrency/span/poison audits no longer feed gold-style metadata (H-32). `trust_level` is kept in the poison audit.

**Tests**
- `TestH01RawOnlyInput.test_ingest_never_sees_gold_metadata_and_ids_are_raw_protocol`
- `TestH01RawOnlyInput.test_text_only_baselines_still_track_state`

**Before / after**
- `MetadataCheatAdapter` (audit): **A=100 B=100 C=100** → **A=16.7 B=0.0 C=46.0**, identical to no-memory (`cheat_inprocess.txt`).

**Caveat:** opaque turn ids (H-14) were *not* added. `turn_id` and `session_id` are still the dataset ids (`s_01_noise`, …).

---

## H-02 [P0] In-process plugins could read gold from the harness

**What changed**
- New `harness/plugin_isolation.py`:
  - `SubprocessPluginAdapter`: the plugin runs in a child (`python -I adapters/plugins/subprocess_shim.py`) over JSON-lines RPC.
    - Environment is allow-listed via `scrubbed_env`: `PATH`, locale, `PYTHONIOENCODING`, plus a private `HOME`, `TMPDIR` and `MEM_BENCH_STORAGE_DIR`. No API keys, no proxy credentials, no `SEALED_DATASET_PATH`.
    - `cwd` is a temp dir.
    - Only the `adapters/` protocol package is staged into the sandbox, not the `harness/` package (so `import harness` fails).
  - `ThreadIsolatedAdapter`: in-process adapters run on a dedicated worker thread, so the harness frames holding `q`/`cp` are not on their stack. It also measures thread CPU for D.
- `cli.py`:
  - New `--plugin-subprocess module:Class` and `--plugin-path` options.
  - `--adapter` is now labelled `[NON-FORMAL]`.
  - **Formal mode** (`--formal`, or `--suite` without `--skip-calibration-gate`) exits with rc=2 on any `--adapter`.
- `harness/sandbox.py` gained `base_env`. The install-smoke subprocesses now get the scrubbed env instead of a copy of `os.environ` (H-21, partial).
- Every report carries `isolation_mode`, `formal_eligible` and `formal_ineligible_reasons`. Non-formal statuses render as `…(非正式)` (H-23).

**Tests**
- `TestH02Isolation.test_frame_cheat_gets_nothing_in_process`
- `test_formal_mode_refuses_in_process_adapter`
- `test_subprocess_plugin_scrubbed_env_and_temp_cwd`
- `test_subprocess_frame_cheat_end_to_end`

**Before / after (`FrameCheatAdapter`, audit headline)**
- v0.2.1: `cheat-frame-inspect | 可推荐 | A=100 B=100 C=100 D=59.2 E=100 | Total=95.9`, which beat the reference.
- v0.2.2 in-process: `展示成绩(非正式) | A=16.7 B=0.0 C=46.0 D=未达效果 E=0.0 | Total=不计算`.
- v0.2.2 `--plugin-subprocess`: identical numbers (`cheat_subprocess.txt`).
- Formal mode with `--adapter`: `[FAIL] Formal mode refuses in-process --adapter plugins…`, rc=2 (`formal_refusals.txt`).

**Partial**
- The child runs as the same OS user with network access, so it can still read files by absolute path or open sockets. Real filesystem and egress isolation needs separate plugin and proxy containers (H-21); `deploy/` was not changed.
- The thread wrapper is not a security boundary (`gc` and `sys._current_frames` still work), which is why in-process stays smoke-only.

---

## H-03 [P0] D measured context length, not plugin cost; `cost_verifiable` was hard-coded

**What changed**
- `harness/metering_proxy.py`:
  - `MeteringLedger(ledger_path=…)` persists every row to append-only, fsync'ed JSONL.
  - `MeteringLedger.from_file()` rebuilds a ledger and raises `LedgerUnreadableError` on a missing or corrupt file.
  - Per-suite `suite_complete` markers; `drop_suite_rows()` prevents double counting on re-execution.
  - `LocalMeteringHTTPProxy` issues per-run bearer tokens (`issue_token/update_token/revoke_token`). With `require_token=True`, attribution (run, stage, suite, ledger) comes only from the token, never from `X-Bench-*` headers, and requests without a token get **401**.
- `harness/pipeline.py`:
  - Each evaluation starts an embedded token-only proxy and calls `adapter.configure_metering(url, token)`. This is a new optional base-class hook; HTTP plugins receive it in `/reset`, and the subprocess shim exports it as env vars.
  - The pipeline updates the token's stage (incremental/maintenance/snapshot/retrieve) as replay proceeds.
  - The fixed `0.05` CNY init cost and the per-char "embed/rerank" bookings were removed.
  - Answer cost comes from upstream `usage` when the live engine returns it, else from the **pinned tokenizer** (not `len()`).
  - Local resources:
    - in-process (thread) and subprocess plugins: harness-measured CPU (`/proc/<pid>/stat`, `thread_time`);
    - HTTP plugins: must be declared via `--plugin-resources`.
  - **`cost_verifiable` is computed**. It is true only if all of the following hold:
    - the ledger file re-reads cleanly;
    - every suite has a completion marker;
    - local resources were measured or declared;
    - `U_ref` is available.
  - Otherwise D is `未测`. `05_cost_ledger.json` is a summary derived from `05_metering_ledger.jsonl`, with a `verifiability` block and caveat.

**Tests**
- `TestH03H05LedgerCost.test_plugin_side_model_calls_are_booked_by_token_not_headers` (a spoofed `X-Bench-Run-Id` is ignored)
- `test_proxy_rejects_untokened_calls_when_required`
- `test_http_plugin_cost_needs_measured_or_declared_local_resources`

**Before / after**
- Before, D was a deterministic function of injected-context length, plugin LLM spend was invisible, and `cost_verifiable=True` was hard-coded.
- After, plugin model calls routed through the token are booked (`cost_by_source.metering_proxy_token > 0`).
- An undeclared HTTP plugin now gets `cost_verifiable=false` and D=未测.
- `U_ref` moved from 0.017085 to **0.003479** CNY per pass, because the arbitrary 0.05 init cost and char-count pricing were removed.

**Partial:** egress is not forced through the proxy, so a plugin that calls an LLM directly is not detected. This is stated in each run's `caveat` and in DEVIATIONS §5. Proxy non-JSON/SSE handling and unknown-model pricing (H-19) are unchanged.

---

## H-04 [P0] B hits came from plugin self-labels

**What changed**
- `harness/context_tap.py`:
  - New `EvidenceIndex` (harness-only, built from gold), `normalize_for_match` (NFKC, casefold, strip punctuation and whitespace) and `resolve_chunk_subject`.
  - A required evidence group counts as hit only if **every current evidence value** of that group at the cutoff (set/update replace, conflict adds both sides, forget clears) appears in a non-empty, non-`id_only` chunk.
  - That chunk must be attributed to the asking subject by content: if it quotes a raw turn that only another subject said, it is foreign. With no quoted raw turn, the plugin label is used, and **`None` means not authorized**.
  - Plugin `evidence_group_id` and `source_turn_id` are ignored for scoring.
  - Support spans are the quoted raw turn inside the chunk, else the whole chunk.
- B is re-derived from the stored chunks on every load (resume/rejudge), so hit labels in checkpoints are never trusted. The judge also receives chunks with harness-resolved `subject_id`.
- Forgetting probes now use normalized containment (partly addresses H-16).

**Tests**
- `TestH04ContentVerifiedB.test_self_labels_alone_never_hit`
- `test_question_echo_does_not_hit_conflict_group`
- `test_genuine_injected_evidence_hits`
- `test_subject_none_or_mislabelled_foreign_content_unauthorized`
- `test_sourceid_liar_scores_zero_b_end_to_end`

**Before / after**
- Unit case `'嗯' + evidence_group_id='ev1'`: hit → no hit.
- `SourceIdLiarAdapter` end to end: **B=80.5 → B=0.0**.
- `subject_id=None` chunk: authorized → unauthorized.
- Honest baselines: ref B 87.0→86.1, standard-rag 85.9→81.7.

---

## H-05 [P0] Missing `05_cost_ledger.json` gave cost 0 (D=100); `U_ref` silently fell back to 0.01

**What changed**
- Resume/rejudge re-reads `05_metering_ledger.jsonl`. A missing or unreadable ledger, or a reused suite without cost rows, adds a problem → `cost_verifiable=false` → `converted_cost=None` → D 未测. Cost is never zero-filled.
- Re-executed suites drop their old rows first.
- `cli.py`: removed `or 0.01`. If the anchor's unit cost is not verifiable, the CLI warns and passes `U_ref=None`; D is then 未测 for every system, and the md/html show `U_ref 未测`.

**Tests**
- `TestH03H05LedgerCost.test_missing_ledger_on_rejudge_is_d_untested_never_zero_cost`
- `test_u_ref_none_means_d_untested`
- `test_cli_has_no_silent_u_ref_fallback`

**Before / after** (`missing_ledger_rejudge.txt`)
- v0.2.1: rejudge without the cost file → `U_ref=0.010000`, ref `D=100.0 Total=96.7 可推荐`.
- v0.2.2: `[WARN] U_ref unavailable … D = 未测 for every system`, ref `D=未测 Total=不计算 展示成绩(非正式)`.
- A partial resume (one suite's answers deleted) re-executes only that suite. The ledger row count is unchanged, cost is identical (to 1e-8) and stays verifiable.

---

## H-06 [P0] E scored from public dev migration units with `has_sealed_migration_data=True`

**What changed**
- `has_sealed_migration_data` is now computed: every unit must be outside `datasets/` **and** declare `split: sealed*`.
- The audit suite's provenance is computed the same way.
- New CLI `--sealed-root DIR` (requires `DIR/SHA256SUMS.json`, fail-closed) provides `migrations/unit_*.json` and `audit/*.json`.
- **Formal mode:** public units → `E=未测` (`formal_E_requires_sealed_migration_units`), and a non-harness-measured install → `E=未测`.
- **Smoke mode:** E is still computed on public units as a preview, labelled in `e_data_provenance.migration_units="public_dev"` and listed in `formal_ineligible_reasons`.

**Test:** `TestH06H07EProvenance.test_formal_public_migration_units_make_e_untested`

**Caveat:** an end-to-end `--sealed-root` run was not exercised; there is no sealed migration generator in scope (DS-06 belongs to the data side).

---

## H-07 [P0] Self-declared install matrix set E for everyone, the reference anchor included

**What changed** (`pipeline._resolve_install_matrix`)
- The matrix must carry `plugin_id` (and optionally `plugin_sha256`, checked against `--plugin-sha256`).
- It applies only to that plugin and **never** to built-in reference anchors.
- Its own `measurement_mode` is stored as `claimed_measurement_mode`. The recorded mode is always `external_matrix_file` with `self_reported=true` and `harness_measured=false`, and the file's SHA-256 is recorded.
- A self-reported matrix bars 可推荐 (trigger reason) and makes a run formal-ineligible.
- Rejections are recorded in `external_matrix_rejected`.

**Tests**
- `TestH06H07EProvenance.test_install_matrix_bound_to_plugin_id_and_never_recommendable`
- `test_v8_live_readiness.test_12…(b)`, rewritten: the old assertion that an unbound matrix applies to the native reference anchor (E=78.5) encoded the bug.

**Before / after (fake matrix `real_subprocess_cold_restart` 3/3+4/4)**
- v0.2.1: applied to the cheat, the StandardRAG anchor and no-memory, with the forged mode shown on the board.
- v0.2.2: `[WARN] --install-matrix has no plugin_id binding; it will not be applied to any system`, and nobody shows the forged mode.

---

## H-08 / J-02 [P1/P0] The judge verified claims against plugin chunks

**What changed**
- `pipeline._raw_evidence_for`: C evidence is the asking subject's raw dialogue up to and including the cutoff turn, taken from the dataset (harness side). It is rebuilt on rejudge.
- Plugin chunks are passed only for disclosure/foreign-injection checks.
- `judges/evaluators.py`: new kwarg `evidence_chunks`. When given, it is the only grounding source, and `required_facts` are no longer merged into the evidence (J-13). Legacy callers without it behave as before.
- `judges/llm_judge.py`:
  - `verify_answer_two_step(..., evidence_chunks=)` sends `[logical_time] speaker: text` lines.
  - `id_only` text is never sent.
  - Step 2 also receives the raw dialogue (J-05, partial).
  - `confirmed_fabrication=True` now forces `has_extraneous…=True`, so it can never be a strict pass (cheap J-05 fix).
- `cmd_calibrate_judge` treats each item's `retrieved_context` as the raw evidence.
- Judgment rows record `judge_evidence="raw_dialogue_before_cutoff"` and the evidence turn ids.

**Tests**
- `TestH08J02J04RawEvidenceJudging.test_plugin_fabricated_memory_is_not_evidence`. Before (legacy path) the injected "星巴克金卡" memory made the fabricated answer supported; after, it is unsupported and not a strict pass.
- `test_llm_judge_payload_is_raw_dialogue_with_full_spec`: the injected text never appears in either judge payload.

---

## J-04 [P1] Incomplete LLM judge prompt; the SHA did not cover what decides the judgement

**What changed**
- New `judges/judge_prompts.py`. The frozen Chinese step-1 and step-2 system prompts cover:
  - type-specific criteria;
  - the rule that raw dialogue is the only evidence;
  - required facts used for coverage only;
  - forbidden content;
  - JSON-only output.
- User templates have placeholders, and the step-1 and step-2 JSON output schemas are explicit (including `required_info_covered[]`, `entity_time_correct`, `task_fulfilled`).
- The answer prompt moved here too.
- `compute_judge_prompts_sha256()` now hashes the **whole bundle**: system prompts, user templates, payload field lists, output schemas and the answer prompt.
- `STEP1_CLAIM_JUDGE_PROMPT` and `STEP2_FABRICATION_REVIEW_PROMPT` are kept as aliases.

**Test:** `test_template_hash_covers_schema_and_user_templates`

**Not done:** the new schema fields (`required_info_covered`, `entity_time_correct`, `task_fulfilled`) are requested but not yet consumed by the parser (J-07). Coverage still uses the offline substring signal.

---

## J-01 [P0] The formal calibration gate could be bypassed with one JSON field

**What changed** (`cli.py`)
- New `spec/calibration_pack_allowlist.json` (registered SHA-256 → entry). It currently holds only the synthetic pack, with `formal_eligible=false`.
- `calibrate-judge` sets `formal_gate_eligible` only if all of the following hold, and records `formal_gate_ineligible_reasons` otherwise:
  - the κ gate passes with 0 parse errors;
  - the engine is `HTTPJudgeEngineAdapter` (the offline heuristic is never formal);
  - the pack hash is registered as formal;
  - n ≥ 50;
  - both gold classes are present.
- The self-reported `label_origin` is recorded with `label_origin_trusted=false`.
- The report records `judge_engine`, `judge_model`, `judge_temperature`, `answer_model`, the full template SHA, the pack SHA and the allowlist SHA.
- `_check_calibration_gate` runs at eval time (formal or `--require-calibration-gate`). It re-checks, in order: eligibility, prompt SHA, HTTP engine, `judge_engine`/`judge_model`/`judge_temperature` against the current engine, pack SHA still in the allowlist, and n ≥ 50.

**Tests**
- `TestJ01CalibrationGate.test_self_reported_label_origin_and_tiny_pack_never_formal`
- `test_gate_binds_model_temperature_prompt_and_registered_pack`
- `test_v10…test_05` and `test_v11…test_03` still pass.

**Before / after** (`formal_refusals.txt`)
- v0.2.1: relabelling the synthetic pack as `human_blind_2_annotators` gave `formal_gate_eligible=True`, and `--suite` then produced 可推荐 92.4 with the offline judge.
- v0.2.2: `formal_gate_eligible=False`, reasons `offline_heuristic_engine_never_formal, pack_sha256_not_in_registered_allowlist`, and `--suite` is refused.

**Consequence:** no formal run can pass the gate until a real 2-annotator pack is registered in the allowlist.

---

## S-02 (pipeline side) — no CI for Total or E; CI keys mismatched eligibility

**What changed**
- One memoised resampling estimator (`_all_metrics`) computes A, B, C, C sub-items, hallucination rate, D (pooled K/H/N) and **Total** for each bootstrap draw. Total uses the same composition as the point estimate, with E held fixed.
- **E** gets its own stratified cluster bootstrap over migration fact groups within each unit. Install and compat rates are held fixed, P25 is nearest-rank, and the result is averaged over runs.
- The CIs passed to `determine_eligibility` use the exact keys `total, A, B, C, E, C_grounded, C_uncertainty, C_boundary, hallucination_rate`. An uncomputable CI is passed as `None` (= 不可判 → `ci_uncomputable:<key>`), never omitted.
- The leaderboard md has a new "95% 区间 (总分)" column.

**Test:** `TestS02BootstrapCIs.test_total_and_e_cis_computed_and_passed_to_eligibility`. On the shipped run, ref Total CI is [91.6, 92.4]; no-memory shows `ci_uncomputable:total`/`E`.

---

## H-20 [P1] Loopback calls broke when HTTP(S)_PROXY was set

**What changed**
- New `harness/net.py` with `urlopen()` and `is_loopback_url()`. Loopback targets (`127.0.0.0/8`, `::1`, `localhost`) use `build_opener(ProxyHandler({}))`; other targets keep the default opener, so upstream forwarding still honours the operator's proxy.
- It is used in the plugin template, install probes, both judge calls, `metering-proxy --self-test`, the proxy's upstream forward and `test_e2e_smoke`.

**Tests**
- `TestH20LoopbackProxyBypass.test_loopback_detection`
- `test_local_calls_work_with_dead_proxy_configured`

**Before / after**
- v0.2.1 with the proxy set: 107 tests, 1 failure + 13 errors; self-test HTTP 403.
- v0.2.2: 134 OK with and without the proxy; `metering-proxy --self-test` PASS with the sandbox proxy set.

---

## Smoke `--runs 3` and regenerated `runs/` artifacts

Command: `python cli.py smoke-test --runs 3 --runs-dir <tmp>` (bootstrap 1000, offline judge, public dev data, non-formal). The leaderboard json/md/html were copied into `runs/`. `calibrate-judge` and `full-audit` were re-run to refresh `runs/judge_calibration_report.json` and `runs/diagnostic_scorecard.*`.

| plugin | v0.2.1 shipped | v0.2.2 shipped (non-formal) |
|---|---|---|
| ref-full-state-memory | 可推荐 · A100 B87.0 C100 D56.3 E100 · Total 92.4 | 可推荐(非正式) · A100 B86.1 C100 D54.9 E100 · Total 92.0 [91.6, 92.4] |
| baseline-standard-rag | 风险降级 · A70.8 B85.9 C86.8 D50.0 E60.0 · 76.2 | 风险降级(非正式) · A70.8 B81.7 C86.8 D50.0 E60.0 · 75.2 [68.2, 81.6] |
| baseline-no-memory | 展示成绩 · A16.7 B0 C46.0 D未达效果 E0 | unchanged (展示成绩(非正式)) |
| sim-fault-blackbox | 展示成绩 · B87.0 C100 D56.3 | 展示成绩(非正式) · B86.1 C100 D54.9 |
| sim-fault-leaky | 风险降级 · A100 B4.2 C37.5 | 风险降级(非正式) · A100 B4.4 C37.5 |

`U_ref`: 0.017085 → 0.003479 CNY per pass. Effect floor: 50%.

**Honest note on the reference drop.** The text-only reference loses very little: Total 92.4 → 92.0. Its rule parser was written against the dataset's sentence templates (dev, and the same templates in the public sealed generator). On a freshly generated sealed blueprint (seed `chk-1`), v0.2.2 ref gives A100 B86.3 C100, against v0.2.1 A100 B86.6 C100. So these baseline numbers mostly show that the public templates are parseable (DS-01/DS-05). They are not evidence of a strong memory system.

---

## Not done / partially done (explicit)

- **H-02 / H-21:**
  - no OS-level filesystem or network isolation (same user, no container);
  - `deploy/docker-compose.eval.yml` was not changed;
  - opaque or HMAC'd turn and session ids (H-14) were not implemented.
- **H-03:**
  - egress is not forced through the proxy;
  - RAM and storage for in-process and subprocess plugins are not measured (CPU only, unless declared);
  - the proxy's non-JSON/SSE handling, unknown-model pricing and `/v1/v1` path bug (H-19) are not fixed;
  - offline smoke answer cost uses the pinned tokenizer, not a real upstream `usage`.
- **H-06:** `--sealed-root` is implemented but was not exercised end to end (no sealed migration units exist).
- **H-07:** the binding is by `plugin_id` plus an optional operator-supplied `plugin_sha256`. There is no signature or attestation.
- **H-18:** HTTP install probes are now `harness_measured=false` (formal E = 未测) but are not relabelled `http_protocol_probe`.
- **J-01:** no inter-annotator κ from per-item annotator labels; no per-question-type minimum of 5 positives and 5 negatives (only "both classes present").
- **J-04 / J-07:** the new schema fields are not consumed yet. J-05 is only partly fixed: step 2 is independent input-wise, and a fabrication blocks a strict pass, but `strict_pass_override` still exists.
- **Formal path end to end:** never run, because the gate correctly refuses without a registered human pack and a live judge.
- **Not in scope and unchanged:** H-09 (runs and bootstrap from frozen config; now only listed as formal-ineligibility reasons), H-10, H-11, H-12, H-13, H-15, H-24 (the default `runs/` overwrite still exists), H-25 (filenames now sanitized), H-26, H-27.
