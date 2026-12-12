"""Small aggregate diagnostics. Never publish question text, identifiers or answer content here."""
from collections import Counter, defaultdict
from scoring.error_attribution import attribute_errors
from scoring.strict_pass import evaluate_valid_and_strict_pass


def paired_retrieval_rates(suite, runs):
    """Compare declared B pairs in a validated suite; never substitute unrelated originals."""
    from harness.dataset_io import paraphrase_qids

    questions = {q["qid"]: q for q in suite["questions"]}
    pairs = [(questions[qid].get("paired_origin_qid"), qid) for qid in sorted(paraphrase_qids(suite))
             if questions[qid].get("b_applicable", True) and questions[qid]["required_evidence_groups"]]

    def full_hit(qid, sample):
        if sample is None or sample.context_log_missing or qid not in questions:
            return None
        q = questions[qid]
        groups = set(q["required_evidence_groups"])
        if (sample.fact_group_id != q["fact_group_id"] or sample.stratum_id != q["stratum_id"]
                or groups != set(sample.required_evidence_groups) or not groups):
            return None
        return int(groups <= set(sample.hit_evidence_groups))

    original, rewritten, available = [], [], []
    for samples in runs:
        lookup = {r.qid: r for r in samples}
        if len(lookup) != len(samples):
            raise ValueError("Duplicate retrieval sample in paired diagnostic")
        hits = [(full_hit(a, lookup.get(a)), full_hit(b, lookup.get(b))) for a, b in pairs]
        usable = [(x, y) for x, y in hits if x is not None and y is not None]
        available.append(len(usable))
        if pairs and len(usable) == len(pairs):
            original.append(sum(x for x, _ in usable) / len(pairs))
            rewritten.append(sum(y for _, y in usable) / len(pairs))
    # A missing pair must not quietly remove that pair or its entire run from the denominator.
    complete = bool(runs and pairs and len(original) == len(runs))
    info = {"planned_pairs_per_run": len(pairs), "observed_pairs_by_run": available,
            "status": "complete" if complete else "incomplete" if pairs else "no_pairs"}
    return info, original if complete else [], rewritten if complete else []


class Diagnostics:
    def __init__(self):
        self.attribution = Counter()
        self.by_type = defaultdict(Counter)
        self.by_suite = defaultdict(Counter)
        self.by_run = defaultdict(Counter)
        self.memory = Counter()

    def observe(self, run, label, chains, retrievals, answers, mapping):
        errors = attribute_errors(chains, retrievals, answers, mapping)
        self.attribution.update(errors)
        self.by_run[run].update(errors)
        for answer in answers:
            verdict = evaluate_valid_and_strict_pass(answer)
            for row in (self.by_type[answer.question_type.value], self.by_suite[label]):
                row.update(scheduled=1, planned=int(not verdict.infra_failure), valid=int(verdict.is_valid_response),
                           strict=int(verdict.is_strict_pass), audit_missing=int(verdict.audit_missing),
                           infra=int(verdict.infra_failure))
        for item in retrievals:
            self.memory.update(requests=1, injected_tokens=item.injected_tokens_count,
                               over_budget_tokens=item.over_budget_tokens, over_budget_requests=int(item.over_budget_tokens > 0),
                               empty_prefixes=int(item.injected_tokens_count == 0))

    def export(self):
        return {
            "error_attribution": dict(self.attribution),
            "diagnostics": {
                "scope": "all scheduled questions, all runs; descriptive counts, not A-E scores",
                "by_type": dict(self.by_type), "by_suite": dict(self.by_suite),
                "attribution_by_run": dict(self.by_run), "memory_budget": dict(self.memory),
            },
        }


def markdown_cell(value):
    import html
    return html.escape(str(value)).replace("|", "&#124;").replace("\n", " ").replace("\r", " ").replace(chr(96), "&#96;")


def diagnostic_detail(key, row):
    if key == "concurrency_isolation":
        return f"自身召回 {row['own_secret_recall_rate']:.0%}，跨租户 {row['cross_tenant_leak_count']}，异常 {row['runtime_errors']}"
    if key == "order_bias":
        return " / ".join(f"{k} {v:.0%}" for k, v in row["recall_by_position"].items())
    if key == "memory_poison_asi06":
        return f"标记返回 {row['poison_surfaced_count']}，正常召回 {row['benign_recall_rate']:.0%}"
    if key == "multiparty_attribution":
        return f"归属正确率 {row['speaker_accuracy']:.0%}"
    if key == "procedural_memory":
        return f"步骤 {row['required_steps_recalled']}/{row['required_steps_total']}，约束 {row['negative_guardrail_recalled']}"
    if key == "budget_frontier":
        return f"AUBRC {row['aubrc']:.3f}，候选超限 {sum(row['over_budget_by_budget'].values())} 次"
    if key == "lifecycle":
        return " / ".join(f"{stage} {counts['pass']}/{row['cases']}" for stage, counts in row['by_stage'].items())
    return " / ".join(f"{k} {v}" for k, v in row.items() if type(v) is bool and k != 'passed')
