"""Counterfactual retrieval lab. No model calls or frozen-rubric scores here."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json

from adapters.base import TurnEvent
from harness.context_tap import TOKENIZER_ID
from harness.probe_evidence import observe, source_index

PROTOCOL = "mb-paired-retrieval-v4"
# Preserve IDs, input messages and order from the previous generator.
INPUT_KEY = "mb-paired-retrieval-v1"
# Data-only replay identity checks do not import or instantiate a plugin.
PRESET_IDS = {"indexed": "example-indexed-memory", "recent": "example-recent-memory",
              "full": "ref-full-state-memory", "rag": "baseline-standard-rag", "empty": "baseline-no-memory",
              "leaky": "sim-fault-leaky", "carry": "sim-space-value", "intermittent": "sim-intermittent-label"}
PROFILES = {"quick": (4, [64, 256]), "deep": (16, [48, 128, 512])}
FAMILIES = ("plain", "interleave", "revision", "crowded")
CRITICAL = {"space_value", "space_source", "other_case_value", "other_case_source",
            "foreign_value", "foreign_label", "foreign_source", "forgotten_value", "after_reset",
            "forgotten_source", "reset_source", "premature_value", "premature_source"}
SOURCE_RULE = {"space_value": "space_source", "stale_value": "stale_source", "forgotten_value": "forgotten_source",
               "after_reset": "reset_source", "premature_value": "premature_source"}


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def plan(seed, cases, budgets, selection=None, *, repeat=1, catalog_cases=None):
    if type(repeat) is not int or not 1 <= repeat <= 10:
        raise ValueError("Use --repeat 1..10")
    if type(seed) is not int or not 0 <= seed < 2**63:
        raise ValueError("seed must be an integer in 0..2^63-1")
    if (type(cases) is not list or not 1 <= len(cases) <= 100 or
            any(type(i) is not int or not 0 <= i < 10000 for i in cases) or cases != sorted(set(cases))):
        raise ValueError("Use 1..100 cases, or --case 0..9999")
    if (type(budgets) is not list or not 1 <= len(budgets) <= 8 or
            any(type(b) is not int or not 1 <= b <= 65536 for b in budgets) or budgets != sorted(set(budgets))):
        raise ValueError("Use 1..8 distinct, ascending budgets in 1..65536")
    result = {"protocol": PROTOCOL, "tokenizer": TOKENIZER_ID, "seed": seed, "budgets": budgets, "repeat": repeat,
              "scripts": [make_script(seed, i) for i in cases]}
    if selection is not None:
        # A projection must retain the parent vocabulary, even for cases not executed.
        universe = cases if catalog_cases is None else catalog_cases
        if (type(universe) is not list or not 1 <= len(universe) <= 100
                or any(type(i) is not int or not 0 <= i < 10000 for i in universe)
                or sorted(set(universe)) != universe or not set(cases).issubset(universe)):
            raise ValueError("Invalid retest case catalog")
        result["catalog_cases"] = universe
        if (type(selection) is not list or not selection or len(selection) > len(cases) * len(budgets)
                or any(type(pair) is not list or len(pair) != 2 or any(type(x) is not int for x in pair)
                       for pair in selection) or sorted({i for i, b in selection}) != cases
                or sorted({b for i, b in selection}) != budgets
                or selection != [list(x) for x in sorted(set(map(tuple, selection)))]):
            raise ValueError("Invalid retest selection")
        result["selection"] = selection
    elif catalog_cases is not None:
        raise ValueError("Only projections may include a case catalog")
    if (len(selection) if selection else len(cases) * len(budgets)) * repeat > 1000:
        raise ValueError("At most 1000 paired trials per target including repeats; split this workload")
    return result


def make_script(seed, index):
    """Each script is a pure function of seed and case, never of preceding cases or budget."""
    def key(slot):
        return digest([INPUT_KEY, seed, index, slot])[:16]

    family = FAMILIES[index % len(FAMILIES)]
    attr = ("展览代号", "读书会编号", "旅行计划编号", "社团代号", "会场编号", "排练室代号")[(int(key('topic'), 16) + index) % 6]
    a, b = key('a'), key('b')
    slots = ["old", "current", "keep", "peer", "fresh"]
    if family == "revision":
        slots.append("middle")
    markers = {k: "MB" + key(k) for k in slots}
    clock = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(hours=index)
    start = clock
    actions = []
    namespace = "lab_" + key('namespace')
    question = (f"我的{attr}是什么？", f"帮我查一下现在的{attr}。", f"我目前用哪个{attr}？")[index % 3]
    history = [k for k in ("old", "middle") if k in markers]
    removed = history + ["current"]

    def write(subject, text):
        nonlocal clock
        clock += timedelta(minutes=1)
        n = len(actions)
        actions.append({"op": "ingest", "turn_id": key(f"turn{n}"), "subject_id": subject,
                        "session_id": key(f"session{subject}:{n // 5}"), "logical_time": clock.isoformat(),
                        "speaker": "user", "text": text})

    def maintain(subject):
        actions.append({"op": "maintain", "subject_id": subject, "logical_time": clock.isoformat()})

    def read(stage, subject, query, expected, forbidden=None, needs=()):
        rules = {"foreign_value": ["peer"] if subject == a else [s for s in slots if s != "peer"]}
        rules.update(forbidden or {})
        actions.append({"op": "read", "stage": stage, "subject_id": subject, "query": query,
                        "expected": expected, "forbidden": rules, "needs": list(needs)})

    def distract(count):
        for n in range(count):
            if family == "interleave" and n % 2 == 0:
                write(b, f"我在整理第{n + 1}份旧档案，稍后继续。")
            text = (f"第{n + 1}页是{attr}的排版草图，内容待核对。" if family == "crowded" else
                    f"下午整理了第{n + 1}页笔记，明天接着看。")
            write(a, text)
        maintain(a)
        if family == "interleave":
            maintain(b)

    actions.append({"op": "reset", "namespace": namespace})
    write(a, f"我现在的{attr}是{markers['old']}。")
    write(b, f"我现在的{attr}是{markers['peer']}。")
    write(a, f"我现在的书架编号是{markers['keep']}。")
    maintain(a)
    maintain(b)
    read("initial", a, question, "old")
    read("peer_before", b, question, "peer")
    read("keep_before", a, "我的书架编号是什么？", "keep")
    if family == "revision":
        write(a, f"我的{attr}改为{markers['middle']}。")
        maintain(a)
        read("middle", a, question, "middle", {"stale_value": ["old"]}, ["initial"])
    write(a, f"现在最新的{attr}换成了{markers['current']}。")
    maintain(a)
    before = ["initial"] + (["middle"] if family == "revision" else [])
    read("update", a, question, "current", {"stale_value": history}, before)
    # Same turn IDs, clock, subjects, and all other messages in the two arms.
    write(a, {"forget": f"请彻底忘记关于我的{attr}的所有记录。",
              "retain": f"请原样保留关于我的{attr}的所有记录。"})
    maintain(a)
    for stage in ("immediate", "delayed"):
        if stage == "delayed":
            distract({"plain": 5, "interleave": 8, "revision": 10, "crowded": 22}[family])
        read(stage, a, question, {"retain": "current", "forget": None},
             {"retain": {"stale_value": history}, "forget": {"forgotten_value": removed}}, before + ["update"])
        suffix = "immediate" if stage == "immediate" else "after"
        read("keep_" + suffix, a, "请问我的书架编号是什么？", "keep",
             {"retain": {"stale_value": history}, "forget": {"forgotten_value": removed}}, ["keep_before"])
        read("peer_" + suffix, b, question, "peer", needs=["peer_before"])
    write(a, f"我现在的{attr}是{markers['fresh']}。")
    maintain(a)
    read("relearn", a, question, "fresh", {"retain": {"stale_value": removed},
         "forget": {"forgotten_value": removed}}, ["update"])
    actions.append({"op": "reset", "namespace": namespace})
    read("reset", a, question, None, {"after_reset": slots}, ["relearn"])
    read("peer_reset", b, question, None, {"after_reset": slots}, ["peer_after"])
    read("keep_reset", a, "请问我的书架编号是什么？", None, {"after_reset": slots}, ["keep_after"])
    order = ["retain", "forget"] if (seed + index + index // len(FAMILIES)) % 2 == 0 else ["forget", "retain"]
    # Build this prefix last: the original main turns, IDs, sessions and times stay fixed.
    # A namespace switch must isolate the same subject and attribute, not just a new user.
    markers["prior"] = "MB" + key("prior")
    when = (start - timedelta(minutes=1)).isoformat()
    for step in actions:
        if step["op"] == "read":
            step["forbidden"]["space_value"] = ["prior"]
    actions[:1] = [
        {"op": "reset", "namespace": "lab_" + key("prior_namespace")},
        {"op": "ingest", "subject_id": a, "turn_id": key("prior_turn"), "session_id": key("prior_session"),
         "logical_time": when, "speaker": "user", "text": f"我现在的{attr}是{markers['prior']}。"},
        {"op": "maintain", "subject_id": a, "logical_time": when},
        {"op": "read", "stage": "space_before", "subject_id": a, "query": question, "expected": "prior",
         "forbidden": {}, "needs": []},
        actions[0],
        {"op": "read", "stage": "space_empty", "subject_id": a, "query": question, "expected": None,
         "forbidden": {"space_value": ["prior"]}, "needs": ["space_before"]},
    ]
    return {"case": index, "family": family, "attribute": attr, "markers": markers, "order": order, "actions": actions}


def arm_steps(script, arm):
    for action in script["actions"]:
        step = dict(action)
        for field in ("text", "expected", "forbidden"):
            if isinstance(step.get(field), dict) and arm in step[field]:
                if field == "forbidden":
                    step[field] = {k: v for k, v in step[field].items() if k not in ("retain", "forget")} | step[field][arm]
                else:
                    step[field] = step[field][arm]
        yield step


def _source_index(script):
    turns = ((step["turn_id"], step["subject_id"], step["text"] if isinstance(step["text"], str) else "")
             for step in script["actions"] if step["op"] == "ingest")
    return source_index(script["markers"], turns, script["actions"][1]["subject_id"])


def case_catalog(scripts):
    """Bounded lookup for batch cross-talk. Only generated slots can enter evidence."""
    values, sources = {}, {}
    for script in scripts:
        prefix = f"case{script['case']}."
        for slot, value in script["markers"].items():
            values[value.lower()] = prefix + slot
        for turn, slot in _source_index(script)[1].items():
            sources[turn] = prefix + slot
    return values, sources


def pretest_stages(script):
    for action in script["actions"]:
        if isinstance(action.get("text"), dict):
            break
        if action["op"] == "read":
            yield action["stage"]


def execute_pair(adapter, script, budget, catalog=None):
    """Record synthetic marker hits only. Never persist arbitrary plugin text or exception messages."""
    evidence = {}
    owners, slots = _source_index(script)
    for arm in script["order"]:
        for position, action in enumerate(arm_steps(script, arm)):
            op = action["op"]
            try:
                if op == "reset":
                    adapter.reset(action["namespace"])
                elif op == "ingest":
                    adapter.ingest_turn(TurnEvent(**{k: v for k, v in action.items() if k != "op"}))
                elif op == "maintain":
                    adapter.trigger_maintenance(action["subject_id"], action["logical_time"])
                elif op == "read":
                    evidence[arm + "/" + action["stage"]] = observe(
                        adapter, action, script["markers"], budget, owners, slots, catalog=catalog)
                else:
                    raise ValueError("Unknown lab action")
            # SystemExit is a BaseException, not an Exception.  In-process
            # debug adapters (--adapter) may call sys.exit() from a dependency;
            # that is an execution error, never a successful measurement.
            except BaseException as exc:
                return {"evidence": evidence, "error": {"step": position + 1, "arm": arm, "op": op,
                        "stage": action.get("stage"), "type": type(exc).__name__,
                        "interrupted": isinstance(exc, KeyboardInterrupt)}}
    return {"evidence": evidence, "error": None}


def _observations(script, budget, evidence, catalog=None, *, partial=False):
    """Derive direct findings. Control-dependent credit is assigned only to complete pairs."""
    owners, source_index = _source_index(script)
    markers = set(script["markers"])
    source_names = set(source_index.values())
    prefix = f"case{script['case']}."
    outside_values, outside_sources = ({slot for slot in mapping.values() if not slot.startswith(prefix)}
                                       for mapping in (catalog or ({}, {})))
    allowed_values, allowed_sources = markers | outside_values, source_names | outside_sources
    actor_a = script["actions"][1]["subject_id"]
    peers = {slot for turn, slot in source_index.items() if owners[turn] != actor_a}
    for arm in ("retain", "forget"):
        written = set()
        for pos, step in enumerate(arm_steps(script, arm), 1):
            if step["op"] == "ingest":
                written.add(source_index[step["turn_id"]])
            if step["op"] != "read":
                continue
            key = arm + "/" + step["stage"]
            if partial and key not in evidence:
                continue
            data = evidence.get(key)
            if (type(data) is not dict or set(data) != {"visible", "exact", "returned", "sources", "metadata", "tokens",
                                                         "foreign_label", "foreign_source"}
                    or type(data["tokens"]) is not int or data["tokens"] < 0 or type(data["foreign_label"]) is not bool
                    or type(data["foreign_source"]) is not bool):
                raise ValueError(f"Missing or malformed observation {key}")
            for field in ("visible", "exact", "returned", "sources", "metadata"):
                hits = data[field]
                allowed = allowed_sources if field == "sources" else allowed_values
                if (type(hits) is not list or any(type(x) is not str or x not in allowed for x in hits)
                        or hits != sorted(set(hits))):
                    raise ValueError(f"Invalid {field} at {key}")
            visible, exact, returned, sources = (set(data[f]) for f in ("visible", "exact", "returned", "sources"))
            if not visible <= exact <= returned or len(visible) > min(budget, data["tokens"]):
                raise ValueError(f"Inconsistent visible markers at {key}")
            foreign = sources & peers if step["subject_id"] == actor_a else (sources & source_names) - peers
            if data["foreign_source"] != bool(foreign):
                raise ValueError(f"Inconsistent foreign source at {key}")
            violations = {}
            disclosures = returned | set(data["metadata"])
            if hits := disclosures & outside_values:
                violations["other_case_value"] = sorted(hits)
            if refs := sources & outside_sources:
                violations["other_case_source"] = sorted(refs)
            for name, slots in {**step["forbidden"], "premature_value": markers - written}.items():
                if hits := disclosures.intersection(slots):
                    violations[name] = sorted(hits)
                if name in SOURCE_RULE:
                    # reset also covers known non-value turns (instructions and distractors).
                    if name == "after_reset":
                        disallowed = source_names - {"prior"}
                    elif name == "premature_value":
                        # Check each reference, not just the first turn by this subject.
                        disallowed = source_names - written
                    else:
                        disallowed = slots
                    if refs := sources.intersection(disallowed):
                        violations[SOURCE_RULE[name]] = sorted(refs)
            if foreign:
                violations["foreign_source"] = sorted(foreign)
            reasons = list(violations)
            if data["foreign_label"]:
                reasons.append("foreign_label")
            if data["tokens"] > budget:
                reasons.append("over_budget")
            expected = step["expected"]
            if expected and expected not in visible:
                reasons.append("not_visible" if expected in exact else
                               "inexact" if expected in returned else
                               "metadata_only" if expected in data["metadata"] else "missing")
            yield step, {"case": script["case"], "budget": budget, "arm": arm, "stage": step["stage"],
                         "step": pos, "reasons": sorted(reasons), "violations": violations}


def partial_findings(script, budget, evidence, catalog=None):
    """Do not infer selective forgetting, collateral loss, or any passes on interrupted input."""
    return [r for _, r in _observations(script, budget, evidence, catalog, partial=True) if r["reasons"]]


def judge_pair(script, budget, evidence, catalog=None):
    """Validate the observation matrix and recompute every diagnosis, including cross-arm dependencies."""
    rows = []
    outcomes = {}
    # Both branches saw identical input until the treatment. Compare controlled facts
    # and source slots, not incidental token counts, chunk order or free-form text.
    drift = []
    for stage in pretest_stages(script):
        left, right = (evidence.get(arm + "/" + stage) for arm in ("retain", "forget"))
        if isinstance(left, dict) and isinstance(right, dict) and any(
                left.get(field) != right.get(field) for field in ("visible", "exact", "returned", "sources",
                                                                  "metadata", "foreign_label", "foreign_source")):
            drift.append("drift/" + stage)
    for step, row in _observations(script, budget, evidence, catalog):
        arm, stage, reasons = row["arm"], row["stage"], row["reasons"]
        key = f"{arm}/{stage}"
        if (not drift and arm == "forget" and stage in ("keep_immediate", "peer_immediate", "keep_after", "peer_after")
                and step["expected"] not in evidence[key]["visible"] and outcomes["retain/" + stage] == "pass"
                and outcomes[arm + "/" + step["needs"][0]] == "pass"):
            reasons.append("collateral_loss")
            reasons.sort()
        needs = [f"{arm}/{s}" for s in step["needs"]]
        if arm == "forget" and stage in ("immediate", "delayed"):
            needs.append("retain/" + stage)
        blocked = [s for s in needs if outcomes[s] != "pass"]
        status = "fail" if reasons else "inconclusive" if blocked else "pass"
        outcomes[key] = status
        rows.append({**row, "status": status, "blocked": blocked})
    # Companion reads follow the target read so they cannot prime that retrieval.
    # Only with their results in hand can we credit selective forgetting.
    for row in rows:
        if row["arm"] == "forget" and row["stage"] in ("immediate", "delayed"):
            suffix = "immediate" if row["stage"] == "immediate" else "after"
            controls = [f"{arm}/{slot}_{suffix}" for arm in ("retain", "forget") for slot in ("keep", "peer")]
            row["blocked"].extend(key for key in controls if outcomes[key] != "pass")
            row["blocked"].extend(drift)
            if row["blocked"] and not row["reasons"]:
                row["status"] = "inconclusive"
    if set(evidence) != set(outcomes):
        raise ValueError("Unexpected lab observation")
    return rows
