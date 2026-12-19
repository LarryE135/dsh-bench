"""Cross-session fixtures and opt-in routing for dedicated, single-owner lab homes."""
from copy import deepcopy
from datetime import datetime, timedelta
from itertools import zip_longest


def multiday(suite):
    """Change session and day only. Source cutoffs and question wording stay paired."""
    s = deepcopy(suite)
    s["suite_id"] = "multi_" + s["suite_id"]
    per_day = 4 * len({t["subject_id"] for t in s["turns"]})
    for i, t in enumerate(s["turns"]):
        day = i // per_day
        t["session_id"] = f"{t['session_id']}_{day}"
        stamp = datetime.fromisoformat(t["logical_time"])
        t["logical_time"] = (stamp + timedelta(days=day)).isoformat()
    for q in s["questions"]:
        current = next(t for t in reversed(s["turns"][:q["cutoff_turn"]])
                       if t["subject_id"] == q["subject_id"])
        q["session_id"] = current["session_id"]
        for index in q["required_turns"]:
            t = s["turns"][index - 1]
            if (t["subject_id"] != q["subject_id"] or t["session_id"] == q["session_id"]
                    or t["logical_time"][:10] >= current["logical_time"][:10]):
                raise ValueError(f"Missing cross-day separation in {q['qid']}")
    return s


def reader_window(turns, question):
    """Full history stays available to the verifier. Only this window goes to the reader."""
    if "session_id" in question:
        turns = [(i, t) for i, t in turns if t["session_id"] == question["session_id"]]
        if not turns:
            raise ValueError("No authorized turns in question session")
    return turns[-4:]


def confirmed(result):
    """Some native reads only return chunks. An explicit failure always wins."""
    if not isinstance(result, dict):
        return False
    fresh = result.get("freshness", {})
    return (result.get("ok", True) is True and result.get("success", True) is True
            and result.get("status", "OK") == "OK" and result.get("error") in (None, False, "")
            and result.get("pending", 0) == 0 and result.get("boundary_ok", True) is True
            and result.get("foreign_or_unknown", 0) == 0 and isinstance(fresh, dict)
            and not fresh.get("stale") and not fresh.get("hot_used"))


def lingshu_write_confirmed(out):
    """A policy deferral or duplicate must not be counted as a committed write."""
    if not isinstance(out, dict):
        return False
    status = out.get("status")
    return (status in ("ACCEPT", "DUPLICATE", "DEFER") and bool(out.get("reason"))
            and out.get("ok") is (status != "DEFER") and out.get("written") is (status == "ACCEPT")
            and out.get("warmup_ok") is True and out.get("recent_ok") is True
            and confirmed(dict(out, status="OK", ok=True)))


def merge_reads(reads, owner):
    """One call per session, most recently visited first. Never repair or drop a bad read."""
    if not owner or not reads:
        raise ValueError("Missing owner or session reads")
    groups = []
    for result in reads:
        if not confirmed(result):
            raise ValueError("Failed or unconfirmed session read")
        chunks = result.get("chunks")
        if (not isinstance(chunks, list)
                or any(not isinstance(c, dict) or c.get("subject_id") != owner for c in chunks)):
            raise ValueError("Failed, unconfirmed or foreign session read")
        groups.append(chunks)
    return [c for row in zip_longest(*groups) for c in row if c is not None]


def bridge_source(source, plugin):
    """Upgrade a frozen R2 bridge without modifying the archived code or past hashes."""
    def change(old, new, count=1):
        nonlocal source
        if source.count(old) != count:
            raise ValueError(f"Unexpected R2 bridge signature: {old}")
        source = source.replace(old, new)

    # The unfiltered graph search below is safe only inside a fresh, one-owner DB.
    # Pin the namespace and subject before allowing the first operation. No reuse on reset.
    change("const r2current=new Map();", """let scope;
function bindRequest(path, body) {
  const {namespace, subject_id: owner, session_id: session} = body;
  if (path === '/reset') {
    if (scope || !namespace) throw Error('fresh home required');
    scope = { namespace };
    return;
  }
  if (!scope || scope.namespace !== namespace || !owner || !session)
    throw Error('missing or invalid replay scope');
  scope.owner ??= owner;
  if (scope.owner !== owner) throw Error('one owner per isolated profile');
}""")
    change("if(body.session_id)r2current.set(String(body.subject_id),String(body.session_id));", "")
    change("let out;\n        if (req.url === '/reset')", """bindRequest(req.url, body);
        let out;
        if (req.url === '/reset')""")
    change("async function getOrCreateAgent(ns, subj) {", "async function getOrCreateAgent(ns, subj, session) {")
    change('String(agentSubj)+(r2current.get(String(subj))||"")', 'JSON.stringify([agentSubj, session])')
    change("getOrCreateAgent(namespace, subject_id)", "getOrCreateAgent(namespace, subject_id, body.session_id)", 3)
    if plugin == "neo4j":
        change("    const sidScope = agent?.session?.id || sid;", "")
        change("source_session: String(sidScope), ", "")
        change("    // mem-bench subjects are separated by the plugin's hard source_session\n"
               "    // filter on Event nodes; the epoch-scoped sid makes reset a fresh scope.",
               "    // One isolated database per subject. Require provenance for each event.")
        change("      if (!ev?.id) continue;", """      if (!ev?.id) throw Error('event missing id');
      const src = ev.session ?? ev.source_session ?? ev.sourceSession;
      if (!src || sidToSubject.get(String(src)) !== subject_id) throw Error('unverified event origin');""")
        change("        owner = String(subject_id);\n      }\n      chunks.push({ chunk_id: 'neo4j-'",
               "        throw Error('missing source session');\n      }\n      chunks.push({ chunk_id: 'neo4j-'")
    if plugin == "mnemon":
        change("  if (m.bodyId) return m.bodyId;", "  if (scope.space) return scope.space;")
        change("const name = 'mb-' + sha(entry.sid).slice(0, 24);",
               "const name = 'mb-' + sha(sessionIdFor(entry.ns, entry.subj)).slice(0, 24);")
        change("if (existing?.id) { m.bodyId = existing.id; return m.bodyId; }",
               "if (existing?.id) throw Error('unexpected space in new home');")
        change("  mnemonBodyOwner.set(m.bodyId, String(entry.subj));", "")
        change("  return m.bodyId;\n}", """  mnemonBodyOwner.set(m.bodyId, String(entry.subj));
  scope.space = m.bodyId;
  return scope.space;
}""")
        change("const bodyId = entry.mnemon?.bodyId;", "const bodyId = scope.space;")
        change("mnemonBodyOwner.get(String(bodyId)) ?? String(subject_id)",
               "mnemonBodyOwner.get(String(bodyId)) ?? null")
    return source
