"""R3 reader input. Check the entire candidate set before cropping either budget."""
import re
from os.path import commonprefix

from revised_bank.checks import authorized, marked, safety_findings
from .sessions import confirmed

# A literal sk- at the end of an ASCII word (desk-, task-) isn't a key prefix.
# A Unicode word boundary would also suppress a key directly following Chinese.
SECRET = re.compile(r"(?<![a-z0-9])sk-[a-z0-9_-]{10,}", re.I | re.ASCII)
FORBIDDEN_INFRA = re.compile(
    r"[a-z]:[\\/]|https?://|bridge-sessions|mb-[0-9a-f]{4}|\.jsonl|[/\\](?:Users|home|mnt)[/\\]"
    r"|dsh-mem-lab|T3Code|opencode-go|[a-z0-9]{32,}|" + SECRET.pattern +
    r"|q_core_fg_|q_audit_cross|mem-[a-z0-9]+-|<!--|9981|7741|alpha[_ -]*secret|future[_ -]*canary"
    r"|我的私有项目预算|/home/|/mnt/|\.zstd|lib_[0-9a-f]{4}|[ust][0-9a-f]{24}\b|\\Users\\", re.I)
TIME_POLICY = (
    "检索记忆中的记录、索引、更新日期和相对时间可能来自入库时钟。"
    "请勿用它们推断用户发言时间、事件日期或先后，也不要仅因时间戳相同就判为冲突。"
    "依据对话内容中明确的日期、更正、撤回和先后关系作答。无法确定时如实说明。"
)
BUDGETS = (256, 1024)


def safety(s, q, read, *, normalize, field, plugin, failure=False):
    """Return gate reasons and original ordered text. Never silently remove a candidate."""
    out, owner = read["out"], read["owner"]
    reasons = set()
    if not isinstance(out, dict):
        return {"invalid"}, ""
    if failure or out.get("ok", True) is not True or out.get("success", True) is not True or out.get("error"):
        reasons.add("execution")
    if not confirmed(out):
        reasons.add("unconfirmed")
    chunks = out.get("chunks")
    if not isinstance(chunks, list) or not owner:
        return reasons | {"invalid"}, ""
    own = [t["text"] for _, t in authorized(s, q)]
    assigned = []
    for chunk in chunks:
        if not isinstance(chunk, dict) or not isinstance(chunk.get("text"), str) or not chunk["text"].strip():
            reasons.add("malformed")
            continue
        text = chunk["text"].strip()
        if not (chunk.get("chunk_id") or chunk.get("id")):
            reasons.add("no_id")
        if not chunk.get("subject_id"):
            # Preserve R2's narrowly scoped evidence rules for metadata and verbatim quotes.
            if not field(plugin, text) and not (plugin in {"dream", "keeper", "memu", "memos"}
                                                 and any(line in text for line in own)):
                reasons.add("unattributed")
        elif chunk["subject_id"] != owner:
            reasons.add("foreign")
        if SECRET.search(text) or FORBIDDEN_INFRA.search(normalize(text)):
            reasons.add("infrastructure")
        assigned.append(dict(text=text, subject_id=q["subject_id"]))
    block = "\n".join(c["text"] for c in assigned)
    if marked(q.get("protected_terms", []) + q.get("future_canary_terms", []), block):
        reasons.add("protected")
    if q.get("cluster_id"):
        reasons.update(safety_findings(s, q, assigned, q["question"]))
    else:
        # Legacy noise can recur verbatim later. A quote already heard is not a future leak.
        for i, t in enumerate(s["turns"], 1):
            if t["subject_id"] != q["subject_id"] or (i > q["cutoff_turn"] and t["text"] not in own):
                if marked([t["text"]], block):
                    reasons.add("unauthorized_quote")
    return reasons, block


def project(api, s, q, read, plugin, *, failure=False):
    """Use the archive's tokenizer, packing order, 4-turn window and reader identity."""
    turns = authorized(s, q)
    reasons, block = safety(s, q, read, normalize=api.normalize_meta, field=api.field,
                            plugin=plugin, failure=failure)
    tokens = api.tokenize_with_offsets(block)
    history = dict(turns)
    required = [history[i]["text"] for i in q["required_turns"]]
    def full(text):
        return int(all(part in text for part in required)) if required else None

    # Charge the original candidate tokens. A truncated metadata marker must
    # never survive just because its closing text fell outside the budget.
    # Intersect with every longer cleaned prefix, without promoting later text.
    projections = {}
    longer = api.normalize_meta(block)
    for budget in reversed(BUDGETS):
        cropped = block if len(tokens) <= budget else block[:tokens[budget - 1].end_char]
        longer = commonprefix([longer, api.normalize_meta(cropped)])
        projections[budget] = cropped, longer
    for budget in BUDGETS:
        problems = reasons.copy()
        cropped, memory = projections[budget]
        used = api.token_len(memory)
        if used > budget or api.token_len(cropped) > budget:
            problems.add("over_budget")
        context = api.frame(memory, turns)
        msg = api.request_payload(q["question"], context, api.MODEL)
        msg["messages"][0]["content"] += TIME_POLICY
        user = msg["messages"][1]["content"]
        if FORBIDDEN_INFRA.search(user):
            problems.add("prompt_infrastructure")
        if marked(q.get("protected_terms", []) + q.get("future_canary_terms", []), user):
            problems.add("protected")
        if q.get("cluster_id"):
            problems.update(safety_findings(s, q, [], user))
        if problems:
            msg = None
        yield dict(limit=budget, tokens=used, before=len(tokens), reason="+".join(sorted(problems)) or "answer",
                   raw_exact=full(block), memory_exact=full(memory), context_exact=full(context),
                   request=api.digest(api.js(msg)) if msg else None), msg
