"""Generate the R2 bank and mapping from the pinned public workload."""
from hashlib import sha256
import csv
import io
import json

from public_replay import load_suites

from . import cases
from .migration import migration

FROZEN = "47e87844c955b4f5e1d0e8ce21799cc45a6195f809bc2a133380c4d9a95b7cbe"


def load_legacy():
    data = encode({"suites": list(load_suites().values())})
    if sha256(data).hexdigest() != FROZEN:
        raise ValueError("Frozen public suite changed")
    return json.loads(data)


def packs(legacy):
    # Each suite is a self-contained, chronological run. No other suite should have been ingested.
    main = [*cases.updates(), cases.partial(), cases.corrections(), cases.conflicts(),
            cases.withdrawal(), cases.cross(), migration(legacy, 1), migration(legacy, 2),
            migration(legacy, 2, "template"), migration(legacy, 3), migration(legacy, 4)]
    controls = [migration(legacy, d, "template") for d in (1, 3, 4)]
    controls.extend(migration(legacy, 2, variant) for variant in ("rotate", "delay"))
    controls.extend(migration(legacy, 4, variant) for variant in ("short", "neutral"))
    controls.append(cases.withdrawal(extra=True))
    return {"suites": main}, {"suites": controls}


def items(pack):
    for suite in pack["suites"]:
        for q in suite["questions"]:
            yield suite, q


def revision(qid):
    if qid == "q_multihop_05_10":
        return "原联答归在第 10 链。保留两条当前证据并与 05、10 单问共用统计簇。"
    if qid == "q_audit_cross_01":
        return "原日程无细项。两个方向各测本人中性码和授权日程联答加拒绝，另标禁发码。"
    if qid.startswith("m"):
        return ("原固定模板、固定位置、固定间隔。重排主题与间距，另有等长模板对照。"
                + ("长历史扩充为 48 句，含两项目十条近似干扰及长度和干扰对照。" if qid.startswith("m4") else ""))
    n = int(qid[10:12])
    if n <= 10:
        return ("更新前后分证据，仅当前值必需。" + ("两种问法同簇。" if n < 5 else "")
                + {3: "两问均明问品种和名字。", 4: "更正填表错误，限于记录。", 5: "与联答共簇。", 10: "与联答共簇。"}.get(n, ""))
    if n <= 14:
        return {11:"改问项目及未知验收人。", 12:"询问轴体和未知实付额，下一阶段才有金额。",
                13:"改为已知目标和已付学费的阳性对照。", 14:"询问已知午休起点和未知时长。"}[n]
    if n <= 17:
        return ("原火锅选项只在问题中出现，按错误前提改写。另加已生效后撤销的聚餐订单。"
                if n == 16 else "保留错误前提，要求用有依据的现值明确纠正。")
    if n <= 20:
        return "原题仅列一方，原程序从历史补齐。移除问题中的备选值，分别记录双方证据、来源和未决状态。"
    return "原问候仅测输出。另测同一问题的撤回前阳性、撤回后主动查询和无关记录保留。"


def mapping(legacy, main, controls):
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow("old_qid old_suite old_type old_question old_facts new_qids new_types new_suites control_qids change".split())
    for s, old in items(legacy):
        qid = old["qid"]
        pairs = [(suite, q) for suite, q in items(main) if qid in q["old_qids"]]
        optional = [q["qid"] for _, q in items(controls) if qid in q["old_qids"]]
        if not pairs:
            raise ValueError(qid)
        writer.writerow([qid, s["suite_id"], old["question_type"], old["question"], "|".join(old["required_facts"]),
                         "|".join(q["qid"] for _, q in pairs), "|".join(q["question_type"] for _, q in pairs),
                         "|".join(suite["suite_id"] for suite, _ in pairs), "|".join(optional), revision(qid)])
    return buf.getvalue().encode("utf-8-sig")


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2)+"\n").encode()


def artifacts():
    old = load_legacy()
    main, controls = packs(old)
    return {"suites.json": encode(main), "controls.json": encode(controls),
            "mapping.csv": mapping(old, main, controls)}
