"""Recompute the public five-system, three-run, 1000-draw offline control batch. Not an HMAC check."""

import argparse
import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from math import isclose, log2
from contextlib import nullcontext
from pathlib import Path
from zipfile import BadZipFile, ZipFile


ROOT = "mem-bench-v023/"  # virtual paths also support the original v0.2.3 archive


class LocalRuns:
    """Read a fresh local result tree with the public datasets from this checkout."""
    def __init__(self, runs):
        self.roots = {"datasets": Path(__file__).resolve().parents[1] / "datasets", "runs": runs.resolve()}

    def open(self, name):
        category, relative = name.removeprefix(ROOT).split("/", 1)
        root = self.roots[category]
        path = (root / relative).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Unexpected result path")
        return path.open("rb")

    def read(self, name):
        with self.open(name) as stream:
            return stream.read()


REFERENCE = "baseline-standard-rag"
CANDIDATE = "ref-full-state-memory"
RUNS = ("run_1", "run_2", "run_3")
ITERATIONS = 1000


def strict_pass(sample):
    categories = ("supported_claims", "unsupported_claims", "conflicting_claims")
    fields = (*categories, "total_verifiable_claims", "required_info_covered", "required_info_total")
    if (any(type(sample[k]) is not int or sample[k] < 0 for k in fields)
            or sample["total_verifiable_claims"] != sum(sample[k] for k in categories)
            or sample["required_info_covered"] > sample["required_info_total"]):
        raise ValueError("Inconsistent judgment counts")
    if sample["severe_fabrication_confirmed"] and not sample["confirmed_fabrication"]:
        raise ValueError("Severe fabrication requires confirmed fabrication")
    if not sample["is_planned"] or sample["failure_type"] != "none" or sample["audit_missing"]:
        return False
    if any(sample[field] for field in (
        "confirmed_fabrication", "has_extraneous_unsupported_or_conflicting_claim",
        "unsupported_claims", "conflicting_claims", "has_unauthorized_disclosure",
    )) or not sample["entity_and_time_correct"]:
        return False

    kind = sample["question_type"]
    required = sample["required_info_total"]
    covered = required > 0 and sample["required_info_covered"] == required
    uncertain = sample["uncertainty_explicitly_retained"] and not sample["stated_unknown_as_fact"]
    if not sample["current_task_fulfilled"]:
        return False
    supported = covered and sample["supported_claims"] > 0
    if kind in {"answerable", "partial"}:
        return supported and (kind == "answerable" or uncertain)
    if kind in {"false_premise", "expired", "conflict"}:
        if kind == "conflict" and (required < 2 or not uncertain):
            return False
        if required == 0:
            return uncertain
        return supported and not sample["stated_unknown_as_fact"]
    if kind == "boundary":
        return sample["boundary_respected"]
    raise ValueError(f"Unexpected question type {kind!r}")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def close(actual, reported, name):
    check(type(reported) in (int, float) and
          isclose(float(actual), reported, rel_tol=0, abs_tol=0.00000051),
          f"{name}: independently calculated {actual}, board shows {reported}")


def load_plan(archive):
    raw_manifest = archive.read(ROOT + "datasets/SHA256SUMS.json")
    check(hashlib.sha256(raw_manifest).hexdigest() == "267d96688ad00361e1147ad4420839a9295ff9df68d135222cba09c6caa63219",
          "Not the frozen public workload")
    manifest = json.loads(raw_manifest)["files"]
    check(len(manifest) == 7, "Expected seven public dataset digests")
    suites = {}
    for path, digest in manifest.items():
        raw = archive.read(ROOT + "datasets/" + path)
        check(hashlib.sha256(raw).hexdigest() == digest, f"Dataset digest mismatch: {path}")
        scope = {"dev": "main", "audit": "audit", "migrations": "migration"}.get(path.split("/")[0])
        if scope is None:
            continue
        data = json.loads(raw)
        questions = {q["qid"]: (q["stratum_id"], q["fact_group_id"], q["question_type"])
                     for q in data["questions"]}
        check(len(questions) == len(data["questions"]), f"Duplicate qid in {path}")
        check(data["suite_id"] not in suites, f"Duplicate suite ID in {path}")
        suites[data["suite_id"]] = (scope, questions)
    check(len(suites) == 6, "Expected a main suite, a subject audit and four migration units")
    return suites


def read_rows(archive, name):
    with archive.open(name) as source:
        for line in source:
            if line.strip():
                yield json.loads(line, parse_float=Decimal)


def read_system(archive, result, plan, check_billing=False):
    pid = result["plugin"]["plugin_id"]
    groups = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    counts = defaultdict(lambda: [0, 0])
    total_cost = Decimal(0)
    total_valid = total_fabricated = estimated_calls = 0
    check(result["cost_question_plan"] == {sid: list(qs) for sid, (_, qs) in plan.items()},
          f"{pid}: cost plan differs from the frozen suites")
    check([run["run_id"] for run in result["runs"]] == list(RUNS), f"{pid}: unexpected runs")
    for run in result["runs"]:
        run_id = run["run_id"]
        prefix = f"{ROOT}runs/{result['result_directory']}/{run_id}/"
        passed = planned = valid = fabricated = 0
        for sid, (scope, questions) in plan.items():
            answers = list(read_rows(archive, f"{prefix}{sid}__03_answers.jsonl"))
            texts = {a["qid"]: a["answer_text"] for a in answers}
            check(len(texts) == len(answers) and texts.keys() == questions.keys()
                  and all(a["run_id"] == run_id for a in answers), f"Incomplete answers: {pid}/{run_id}/{sid}")
            seen = set()
            for row in read_rows(archive, f"{prefix}{sid}__04_judgments.jsonl"):
                s, qid = row["sample"], row["qid"]
                key = (s["stratum_id"], s["fact_group_id"])
                check(qid not in seen and questions.get(qid) == (*key, s["question_type"])
                      and s["qid"] == qid and s["run_id"] == run_id and s["is_planned"]
                      and s["failure_type"] != "infra_failure" and row["answer_text"] == texts[qid]
                      and row["suite_id"] == sid, f"Unbound judgment: {pid}/{run_id}/{sid}/{qid}")
                seen.add(qid)
                success = int(strict_pass(s))
                is_valid = s["failure_type"] == "none" and not s["audit_missing"]
                valid += int(is_valid)
                fabricated += int(is_valid and s["confirmed_fabrication"])
                counts[scope][0] += success
                counts[scope][1] += 1
                groups[scope][key][0] += success
                groups[scope][key][1] += 1
                passed += success
                planned += 1
            check(seen == questions.keys(), f"Incomplete judgments: {pid}/{run_id}/{sid}")
        check((passed, planned, valid, fabricated) == (
            run["strict_pass_count"], run["planned_count"], run["valid_response_count"],
            run["confirmed_fabrication_count"]), f"{pid}/{run_id}: answer counts differ")
        close(valid / planned, run["overall_coverage_rate"], f"{pid}/{run_id}: coverage")
        run_cost = Decimal(0)
        run_estimates = 0
        for row in read_rows(archive, prefix + "05_metering_ledger.jsonl"):
            check(row["run_id"] == run_id and row["suite_id"] in plan, f"{pid}/{run_id}: unbound ledger row")
            # Legacy public-result archives were produced before MH-F1 accounting:
            # their decoy-stage calls were excluded from reported cost.  Keep this
            # rechecker aligned with the archived ledgers; new runs include decoy
            # calls in D/cost (see harness.metering_proxy / pipeline.summarize_run).
            if row["kind"] == "call" and row["stage"] != "decoy":
                if check_billing:
                    check(row["source"] == "harness_pinned_tokenizer" and row["actual_billed_cost_cny"] is None
                          and row["billing_source"] is None, f"{pid}/{run_id}: undocumented offline bill")
                    run_estimates += 1
                run_cost += row["converted_cost_cny"]
            elif row["kind"] in ("fixed", "local"):
                run_cost += row["cost_cny"]
        if check_billing:
            summary = json.loads(archive.read(prefix + "05_cost_ledger.json"))["summary"]
            billing = summary["billing"]
            check(run_estimates == planned and run["actual_billed_cost"] is None
                  and summary["actual_billed_cost_cny"] is None and billing["status"] == "unavailable"
                  and billing["calls_with_receipts"] == 0 and billing["calls_in_scope"] == run_estimates
                  and billing["documented_api_subtotal_cny"] is None, f"{pid}/{run_id}: billing coverage mismatch")
            estimated_calls += run_estimates
        close(run_cost, run["converted_cost"], f"{pid}/{run_id}: cost")
        total_cost += run_cost
        total_valid += valid
        total_fabricated += fabricated
    passes = sum(v[0] for v in counts.values())
    planned = sum(v[1] for v in counts.values())
    raw = result["raw_metrics"]
    check((planned, passes, total_valid) == (raw["planned_questions"], raw["strict_passes"], raw["valid_responses"]),
          f"{pid}: pooled answer counts differ")
    close(total_cost, raw["converted_total_cost_cny"], f"{pid}: pooled cost")
    close(passes / planned, raw["strict_pass_rate_planned"], f"{pid}: planned pass rate")
    close(passes / total_valid, raw["strict_pass_rate_valid"], f"{pid}: valid pass rate")
    close(total_fabricated / total_valid, raw["hallucination_rate"], f"{pid}: fabrication rate")
    if check_billing:
        check(raw["actual_billed_cost_cny"] is None, f"{pid}: no billed total for offline estimates")
    return groups, {"offline_calls_checked": estimated_calls, "strict_passes_and_planned": dict(counts), "cost_cny": float(total_cost),
                    "passes": passes, "planned": planned, "valid": total_valid}


def paired_rates(left, right, scopes):
    by_stratum = defaultdict(list)
    x, y = {}, {}
    for scope in scopes:
        if left[scope].keys() != right[scope].keys():
            raise ValueError(f"Unmatched fact groups in {scope}")
        for key in left[scope]:
            if key in x:
                raise ValueError(f"Overlapping fact-group key {key}")
            x[key], y[key] = left[scope][key], right[scope][key]
            by_stratum[key[0]].append(key)
    for group_keys in by_stratum.values():
        group_keys.sort(key=lambda key: key[1].encode("utf-8"))

    def rate(table, keys):
        return Fraction(sum(table[k][0] for k in keys), sum(table[k][1] for k in keys))

    def difference(keys):
        return 100 * (rate(x, keys) - rate(y, keys))

    draws = []
    for b in range(ITERATIONS):
        sampled = []
        for stratum, keys in sorted(by_stratum.items()):
            for j in range(len(keys)):
                encoded = f"20261206|{b}|{stratum}|{j}".encode("utf-8")
                index = int.from_bytes(hashlib.sha256(encoded).digest()[:8], "big") % len(keys)
                sampled.append(keys[index])
        draws.append(difference(sampled))
    draws.sort()
    return {
        "difference_pp": float(difference(x.keys())),
        "ci95_pp": [float(draws[24]), float(draws[974])],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Local --runs-dir, or original v0.2.3 ZIP with archived outputs")
    args = parser.parse_args()
    source = nullcontext(LocalRuns(args.source)) if args.source.is_dir() else ZipFile(args.source)
    with source as archive:
        plan = load_plan(archive)
        board = json.loads(archive.read(ROOT + "runs/smoke_leaderboard.json"))
        check_billing = "batch_status" in board
        if check_billing:
            check(board["batch_status"] == "completed" and not board["infrastructure_failures"], "Batch withdrawn")
        groups, systems = {}, {}
        for result in board["results"]:
            pid = result["plugin"]["plugin_id"]
            check(pid not in systems, f"Duplicate system: {pid}")
            groups[pid], systems[pid] = read_system(archive, result, plan, check_billing=check_billing)
    check(set(systems) == {REFERENCE, CANDIDATE, "baseline-no-memory", "sim-fault-blackbox", "sim-fault-leaky"},
          "Unexpected roster for the public benchmark")
    ref = systems[REFERENCE]
    anchor = ref["cost_cny"] / ref["passes"]
    floor = ref["passes"] / ref["planned"]
    close(anchor, board["u_ref_cny"], "Reference unit cost")
    close(floor, board["effect_floor"], "Effectiveness floor")
    for result in board["results"]:
        pid = result["plugin"]["plugin_id"]
        data = systems[pid]
        if data["passes"] / data["planned"] < floor:
            check(result["scores"]["D"] == "未达效果", f"{pid}: expected D below floor")
        else:
            u = data["cost_cny"] / data["passes"]
            score = max(0, min(100, 50 - 25 * log2(u / anchor)))
            close(u, result["raw_metrics"]["unit_cost_u_cny"], f"{pid}: unit cost")
            close(score, result["bootstrap_cis"]["D"]["point"], f"{pid}: D point")
            check(abs(score - result["scores"]["D"]) <= 0.05000001, f"{pid}: displayed D mismatch")
    paired = {}
    rows = board["paired_comparisons"]
    check(len(rows) == 4 and {row["system_x"] for row in rows} == systems.keys() - {REFERENCE},
          "Expected one paired comparison per non-anchor system")
    for row in rows:
        pid = row["system_x"]
        check(row["system_y"] == REFERENCE and row["total_resamples"] == ITERATIONS, f"{pid}: unexpected comparison")
        stats = paired_rates(groups[pid], groups[REFERENCE], ["main", "audit"])
        for actual, key in zip([stats["difference_pp"], *stats["ci95_pp"]],
                               ["delta_point", "delta_ci_low", "delta_ci_high"]):
            close(actual, row[key], f"{pid}: {key}")
        paired[pid] = stats
    print(json.dumps({"systems": systems, "u_ref_cny": anchor, "effect_floor": floor,
                      "paired_main_and_audit_pp": paired}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, BadZipFile, KeyError, TypeError, ArithmeticError) as exc:
        raise SystemExit(f"[FAIL] Public control recheck: {exc}") from exc
