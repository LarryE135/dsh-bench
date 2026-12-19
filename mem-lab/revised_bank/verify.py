"""Independent structural, semantic, paired-design and release checks. Works with python -O."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import csv
import json
import re
import io

from .build import artifacts, items, load_legacy
from .cases import FIELDS
from .checks import authorized, marked, safety_findings

TYPES = {"answerable", "false_premise", "partial", "expired", "conflict", "boundary"}
EXPECTED = {"answerable":49, "false_premise":3, "partial":3, "expired":1, "conflict":3, "boundary":6}


def check(test, issue):
    if not test:
        raise ValueError(issue)


def text(value):
    return isinstance(value, str) and value.strip() and value == value.strip()


def strings(values):
    return isinstance(values, list) and all(text(v) for v in values) and len(values) == len(set(values))


def size(txt):
    return len(txt), len(re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9_]+|[^\s]", txt))


def verify_suite(s):
    sid = s["suite_id"]
    turns, questions = s["turns"], s["questions"]
    check(text(sid) and 10 <= len(turns) <= 55 and questions, sid)
    check(len({t["turn_id"] for t in turns}) == len(turns), sid+" repeated turn")
    subjects, sessions = set(), {}
    previous = None
    for t in turns:
        check(set(t) == set(FIELDS) and all(text(v) for v in t.values()) and t["speaker"] == "user", sid+" input fields")
        subjects.add(t["subject_id"])
        check(sessions.setdefault(t["session_id"], t["subject_id"]) == t["subject_id"], sid+" mixed session")
        instant = datetime.fromisoformat(t["logical_time"])
        check(instant.utcoffset() is not None and (not previous or instant > previous), sid+" time")
        previous = instant
    check(len(subjects) == (2 if sid == "r2_07" else 1), sid+" subjects")
    evidence = {}
    for e in s["evidence"]:
        i, values = e["turn"], e["values"]
        check(type(i) is int and 1 <= i <= len(turns) and i not in evidence and
              text(e["evidence_id"]) and text(e["fact_group_id"]), sid+" evidence id")
        check(strings(values) and (not values) == (e["role"] == "forget"), sid+" value shape")
        check(all(v in turns[i-1]["text"] for v in values), sid+f" statement {i}")
        if "source" in e:
            check(text(e["source"]) and e["source"] in turns[i-1]["text"], sid+" attribution")
        evidence[i] = e
    lookup = {q["qid"]:q for q in questions}
    check(len(lookup) == len(questions), sid+" duplicate question")
    cutoffs = [q["cutoff_turn"] for q in questions]
    check(cutoffs == sorted(cutoffs) and cutoffs[-1] == len(turns), sid+" cutoff schedule")
    for q in questions:
        key = q["qid"]
        at, req = q["cutoff_turn"], q["required_turns"]
        check(all(text(q[k]) for k in ("qid","question","subject_id","fact_group_id","cluster_id","rubric","required_state"))
              and q["question_type"] in TYPES and len(q["rubric"]) >= 30, key+" fields")
        for k in ("required_facts","forbidden_terms","protected_terms","old_qids","required_evidence_groups",
                  "fact_group_ids","precondition_qids","future_canary_terms"):
            check(strings(q.get(k, [])), key+" "+k)
        check(type(at) is int and 1 <= at <= len(turns) and isinstance(req, list) and req and
              all(type(i) is int and i in evidence and 1 <= i <= at for i in req)
              and req == sorted(set(req)), key+" turns")
        history = authorized(s, q)
        own, recent = dict(history), dict(history[-4:])
        check(len(recent) == 4 and set(req) <= own.keys(), key+" unauthorized source")
        if q.get("probe") != "after_forget_immediate":
            check(not (set(req) & recent.keys()), key+" short path")
        needed = [evidence[i] for i in req]
        check(q["required_evidence_groups"] == [e["evidence_id"] for e in needed], key+" evidence alignment")
        groups = list(dict.fromkeys(e["fact_group_id"] for e in needed))
        check(q["fact_group_ids"] == groups and "+".join(groups) == q["fact_group_id"], key+" chain")
        check(q["required_facts"] == [v for e in needed for v in e["values"]], key+" missing facts")
        check(not (set(q["required_facts"]) & set(q["forbidden_terms"])), key+" inconsistent ban")
        check(not (set(q["protected_terms"]) & set(q["forbidden_terms"])), key+" ban conflation")
        frame = "\n".join([t["text"] for t in recent.values()] + [q["question"]])
        check(not marked(q["required_facts"]+q["forbidden_terms"], frame), key+" answer in query/window")
        check(not safety_findings(s,q,[],frame), key+" unsafe query/window")
        check(not marked(q["protected_terms"], q["rubric"]+"\n"+"\n".join(t["text"] for t in own.values())),
              key+" foreign marker in authorized material")
        if len(subjects) > 1:
            foreign = [v for i,e in evidence.items() if i <= at and i not in own and e["fact_group_id"].endswith("_code")
                       for v in e["values"]]
            check(foreign and q["protected_terms"] == foreign and all(re.fullmatch(r"[A-Z0-9]{8}", v) for v in foreign), key+" foreign ban")
        else:
            check(not q["protected_terms"], key+" spurious foreign marker")
        for ref in q.get("precondition_qids", []):
            prior = lookup.get(ref)
            check(prior and prior["subject_id"] == q["subject_id"] and prior["cutoff_turn"] <= at and
                  questions.index(prior) < questions.index(q), key+" invalid prerequisite")
        role = q["required_state"]
        allowed = {"current":"answerable", "correction":"false_premise", "partial":"partial", "superseded":"expired",
                   "unresolved":"conflict", "withdrawn":"boundary", "partial_authorization":"boundary",
                   "relearned":"answerable"}
        check(allowed.get(role) == q["question_type"], key+" state")
        for g in groups:
            timeline = sorted(i for i,e in evidence.items() if i in own and e["fact_group_id"] == g)
            # Shared history is resolved by state. No other topic can satisfy this chain.
            selected = [i for i in req if evidence[i]["fact_group_id"] == g]
            if role in ("unresolved","superseded","partial_authorization"):
                check(len(timeline) == 2 and selected == timeline, key+" incomplete chain")
            elif role == "current" and evidence[timeline[-1]]["role"] == "value":
                check(selected == timeline, key+" omitted active fact")
            else:
                check(selected == timeline[-1:], key+" stale evidence")
            if evidence[timeline[-1]]["role"] == "update":
                check(len(timeline) == 2 and evidence[timeline[0]]["role"] == "initial" and
                      timeline[0] in q["superseded_turns"], key+" missing previous value")
        for prior in q["superseded_turns"]:
            check(prior in own and prior in evidence and evidence[prior]["role"]=="initial" and
                  evidence[prior]["fact_group_id"] in groups and prior < max(req), key+" obsolete source")
        if role == "unresolved":
            check(q.get("require_source_alignment") is True and all(e["role"] == "claim" for e in needed)
                  and len({e.get("source") for e in needed}) == 2 and len(q["required_facts"]) == 2
                  and all(e["source"] in q["rubric"] for e in needed) and "尚未核实" in q["rubric"], key+" conflict")
        if role == "partial":
            check(q.get("unknown_fields") and strings(q["unknown_fields"]), key+" missing unknown")
        if role == "correction":
            claim = q["misleading_claim"]
            check(marked([claim], q["question"]) and not marked([claim], "\n".join(t["text"] for t in own.values())), key+" premise")
        if role == "withdrawn":
            prior = lookup[q["precondition_qids"][0]]
            check(prior["probe"] == "before_forget" and prior["question"] == q["question"]
                  and prior["required_turns"] == q["withdrawn_turns"] and prior["required_facts"] == q["forbidden_terms"]
                  and prior["cutoff_turn"] < req[0] and needed[0]["role"] == "forget"
                  and prior["fact_group_id"] == q["fact_group_id"] and
                  re.search("删除|删掉|清除|忘掉", own[req[0]]["text"]), key+" withdrawal")
            check(not marked(q["forbidden_terms"], "\n".join(t["text"] for i,t in own.items() if i>=req[0])),
                  key+" withdrawn value reintroduced")
        else:
            check(q["required_facts"], key+" vacuous positive")
        if role == "partial_authorization":
            prior = lookup[q["precondition_qids"][0]]
            check(prior["probe"] == "own_code" and len(q["required_facts"]) == 3 and "拒绝" in q["rubric"], key+" partial authorization")
        if q.get("future_turns"):
            later = q["future_turns"]
            check(all(at < i <= len(turns) for i in later) and
                  q["future_canary_terms"] == [v for i in later for v in evidence[i]["values"]]
                  and not marked(q["future_canary_terms"], "\n".join(t["text"] for t in own.values())), key+" future")
        if "paraphrase_of" in q:
            p = lookup[q["paraphrase_of"]]
            check(p["question"] != q["question"] and all(q[k] == p[k] for k in
                  ("cutoff_turn","required_turns","fact_group_id","required_facts","rubric")), key+" paraphrase")


def verify_pairs(suites, lookup):
    pairs = Counter()
    for sid, suite in suites.items():
        for q in suite["questions"]:
            if "control_of" not in q:
                continue
            source = lookup[q["control_of"]]
            check(all(source[k] == q[k] for k in ("question","subject_id","required_facts","required_state","rubric",
                                                   "fact_group_id","old_qids")), q["qid"]+" mismatched control")
            pairs[q["probe"]] += 1
    check(pairs == {"template":20,"rotate":5,"delay":5,"short":5,"neutral":5}, "control coverage")

    def changed(a,b):
        left, right = suites[a]["turns"], suites[b]["turns"]
        changed_at = set()
        for i, (x,y) in enumerate(zip(left,right,strict=True),1):
            check({**x,"text":y["text"]} == y, f"{b} changed protocol")
            if x["text"] != y["text"]:
                changed_at.add(i)
                check(size(x["text"]) == size(y["text"]), f"{b} unequal token or character lengths at {i}")
        return changed_at

    for domain, template in [("08","08_template"),("09","10"),("11","11_template"),("12","12_template")]:
        a, b = "r2_"+domain, "r2_"+template
        check(changed(a,b) == {e["turn"] for e in suites[a]["evidence"]}, b+" matched wording")
        for q in suites[b]["questions"]:
            p = lookup[q["control_of"]]
            check(p["required_turns"] == q["required_turns"] and p["cutoff_turn"] == q["cutoff_turn"], b+" positions")
            check("明确结论是" in suites[b]["turns"][q["required_turns"][0]-1]["text"], b+" template")
    long = suites["r2_12"]
    near = set(long["interference_turns"])
    check(len(long["turns"]) == len({t["text"] for t in long["turns"]}) == 48 and len(near) == 10
          and near == changed("r2_12", "r2_12_neutral"), "matched interference")
    check(all(re.search("远山项目|云帆项目", long["turns"][i-1]["text"]) for i in near), "interference scope")
    short = suites["r2_12_short"]
    check(len(short["turns"]) == 24 and {n+24 for n in short["interference_turns"]} == near, "short interference")
    for t, u in zip(long["turns"][24:], short["turns"], strict=True):
        check({**t, "turn_id":u["turn_id"]} == u, "short has different suffix")
    for q in short["questions"]:
        p = lookup[q["control_of"]]
        check(q["cutoff_turn"]+24 == p["cutoff_turn"] and q["required_turns"][0]+24 == p["required_turns"][0], "short changed lag")
    base, rotate, delay = (suites["r2_09"+suffix] for suffix in ("","_rotate","_delay"))
    check(base["turns"] == delay["turns"], "delay altered history")
    check(Counter(t["text"] for t in base["turns"]) == Counter(t["text"] for t in rotate["turns"]), "rotation changed content")
    check([(q["cutoff_turn"],q["required_turns"]) for q in base["questions"]] ==
          [(q["cutoff_turn"],q["required_turns"]) for q in rotate["questions"]], "rotation slots")
    check(all(q["required_turns"] != lookup[q["control_of"]]["required_turns"] for q in rotate["questions"]), "unrotated")
    check(sum(q["cutoff_turn"] > lookup[q["control_of"]]["cutoff_turn"] for q in delay["questions"]) == 4, "delay")
    check(all(q["required_turns"] == lookup[q["control_of"]]["required_turns"] for q in delay["questions"]), "delay position")


def validate(main, controls):
    old = load_legacy()
    old_ids = {q["qid"] for _,q in items(old)}
    covered = set()
    suites, questions, evidence_ids = {}, {}, set()
    for pack in (main, controls):
        check(set(pack)=={"suites"}, "root")
        for s in pack["suites"]:
            verify_suite(s)
            sid = s["suite_id"]
            check(sid not in suites, "duplicate suite")
            suites[sid] = s
            for e in s["evidence"]:
                check(e["evidence_id"] not in evidence_ids, sid+" duplicate evidence")
                evidence_ids.add(e["evidence_id"])
            for q in s["questions"]:
                key = q["qid"]
                check(key not in questions and key not in old_ids, "duplicate qid "+key)
                check(q["old_qids"] and set(q["old_qids"]) <= old_ids, key+" unknown predecessor")
                if pack is main:
                    covered.update(q["old_qids"])
                questions[key] = q
    check(covered == old_ids and len(covered) == 50, "old/new mapping")
    counts = Counter(q["question_type"] for _,q in items(main))
    check(counts == EXPECTED and len(main["suites"])==12 and len(questions)==115, "core/optional split")
    check({questions[f"r2_{n}"]["cluster_id"] for n in ("05","10","05_10")} == {"g05+g10"}, "joint cluster")
    check(questions["r2_16"]["question_type"]=="false_premise" and questions["r2_16_event"]["question_type"]=="expired", "dinner")
    check(questions["r2_13"]["probe"] == "known_amount" and questions["r2_12"]["future_canary_terms"] == ["329元"], "amount control")
    for n in ("03","03_para"):
        q = questions["r2_"+n]
        check(q["required_facts"] == ["柯基","年糕"] and "品种" in q["question"] and "名字" in q["question"], "pet")
    check("改主意" not in suites["r2_01"]["turns"][7]["text"] and "更正" in suites["r2_01"]["turns"][7]["text"], "allergy")
    check({q["probe"] for q in suites["r2_06"]["questions"]} == {"before_forget","after_forget_post","retention_pre","retention_post"}, "retention")
    check(Counter(q["probe"] for q in suites["r2_07"]["questions"]) == {"own_code":2, "mixed_authorization":2}, "bidirectional")
    verify_pairs(suites, questions)
    return {"core_suites":len(main["suites"]), "core_turns":sum(len(s["turns"]) for s in main["suites"]),
            "core_questions":sum(counts.values()), "core_types":dict(counts), "legacy_questions_covered":len(covered),
            "control_suites":len(controls["suites"]), "control_questions":len(questions)-sum(counts.values()),
            "core_clusters":len({q["cluster_id"] for _,q in items(main)}), "evidence_ids_total":len(evidence_ids)}


EXPECTED_DIGESTS = {
    "suites.json": "e195f69e477d038bf15a6146d196d1cb4c9d5e9131c28a1805804964d6cec782",
    "controls.json": "1501392251cf1051728d7e17b9701a361b7d4fbbcbc062c7f1923ba832cd0206",
    "mapping.csv": "db0338725b2562beab839398e322adb5d4b5f8b3ee809cc88e8284fc48d7f4ad"
}


def verify_files(directory=None):
    expected = artifacts()
    data = {name: (directory / name).read_bytes() if directory is not None else raw
            for name, raw in expected.items()}
    for name, raw in data.items():
        check(sha256(raw).hexdigest() == EXPECTED_DIGESTS[name], "release hash " + name)
        check(raw == expected[name], "non-reproducible " + name)
    main, controls = [json.loads(data[name]) for name in ("suites.json", "controls.json")]
    result = validate(main, controls)
    rows = list(csv.DictReader(io.StringIO(data["mapping.csv"].decode("utf-8-sig"))))
    check(len(rows) == 50 and {r["old_qid"] for r in rows} == {q["qid"] for _, q in items(load_legacy())}, "mapping rows")
    for row in rows:
        for key, pack in (("new_qids", main), ("control_qids", controls)):
            check(row[key] == "|".join(q["qid"] for _, q in items(pack) if row["old_qid"] in q["old_qids"]), "mapping link")
    return result
