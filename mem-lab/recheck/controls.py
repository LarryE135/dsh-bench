"""P1 controlled comparisons. Never mix controls into the 65-position score."""
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

from revised_bank.checks import marked
from .retest import ASSISTED

# These are descriptions of the actual bridge treatment, not product defaults.
TREATMENTS = {
    "meow": "memory_remember(fact, importance=1) per turn, reflect/dream off, project search k=20",
    "hippo": "session events with a fixed assistant reply, maintenance barrier, native recall including notices",
    "fish": "fish remember tool, fixed importance=0.7 and subject tags",
    "rofm": "fixed reply and activation shim, host token meter, plugin thresholds, no forced archive or judge",
    "memu": "explicit long_term tool, unpadded user text",
    "keeper": "explicit memory_save fact writes",
    "memsearch": "controlled local search, summarization and automatic injection disabled",
    "dream": "isolated offline runtime, explicit memory_add_turn with a fixed assistant reply",
    "memos": "fixed assistant reply, offline MiniLM, lightweight memory and LLM filter disabled",
    "suzu": "live extraction configured, explicit maintenance, record queue and active index counts",
    "pmem": "standalone database, external projection after high retrieval cap",
    "mnemon": "explicit preference tool, importance=3, policy skips possible",
    "neo4j": "local-hash-1024, managed graph, concept alignment off",
    "reme": "separate extractor runtime, verified note attribution",
    "world": "one synthetic session per owner, conversation findText",
    "dot": "explicit owner add, blocks('her'), no query, facts and recall off",
    "brain": "local-hash-1024, k=3, distillation off",
    "hindsight": "local-hash-1024, owner bank, batch commit",
    "openviking": "local-hash-1024, one session per commit",
    "lingshu": "native hook, verbatim candidates, explicit write dispositions",
}
TRACKS = {
    "xs": "controlled end-to-end, 65 per plugin, no default-use claim",
    "xa": "assisted session fan-out only",
    "ob": "legacy regression only",
    "xc": "paired no-withdrawal control only",
    "nh": "native event path without per-turn forced write, offline diagnostic only",
    "xl": "extended history, controlled bridge",
    "nl": "extended history, native event path",
    "sh": "shared-store boundary diagnostic, raw only",
}
EVENT_PATHS = {
    "meow": "session events, no forced memory_remember, plugin defaults except isolated home, "
            "no agent reasoning, explicit memory_search(query)",
    "dot": "observe/recall(message), local backend without downloads or LLM, log actual fallback mode",
}
PILOT_ALTERNATIVES = {
    **EVENT_PATHS,
    "memu": "P0 explicit long_term with minimum-length padding",
    "rofm": "P0 fixed reply, simulated token meter (70%), heuristic judge and forced compression",
}

# Only these three changed the primary capture path. The other 17 contribute
# their paired withdrawal runs, but do not receive a new 65-question score.
FOCUSED_XS = frozenset({"memu", "rofm", "suzu"})


def jobs(plugins):
    # Counterbalance paired order before any outcomes are known.
    for i, plugin in enumerate(plugins):
        pair = ("xs06", "xc06")
        for key in pair[::(-1 if i % 2 else 1)]:
            yield plugin, key
    yield "lingshu", "sh07"
    for plugin in EVENT_PATHS:
        for prefix in ("xl", "nl"):
            yield plugin, prefix + "12"
        for index in range(1, 13):
            yield plugin, f"nh{index:02d}"
    for plugin in plugins:
        for prefix, count in (("xs", 12), ("xa", 12 if plugin in ASSISTED else 0), ("ob", 6)):
            for index in range(1, count + 1):
                if (prefix, index) != ("xs", 6):
                    yield plugin, f"{prefix}{index:02d}"


def selected_jobs(plugins, scope):
    """Keep the pre-registered order. A limit on the full schedule is not a subset."""
    if scope not in ("full", "focused"):
        raise ValueError("Unknown campaign scope")
    for plugin, key in jobs(plugins):
        if (scope == "full" or key in ("xs06", "xc06", "sh07", "xl12", "nl12")
                or key.startswith("nh") or (plugin in FOCUSED_XS and key.startswith("xs"))):
            yield plugin, key


def control(suite):
    """Same time grid, same queries. Remove obsolete evidence and withdrawal rubrics too."""
    s = deepcopy(suite)
    s["suite_id"] += "_neutral"
    neutral = ("我给阳台边的小凳换了一块蓝色坐垫。", "楼下的花坛今天新添了一小排灌木。",
               "我把刚洗好的桌布晾在院子里了。", "书柜旁边的挂钟换了一节新电池。")
    by_id = {q["qid"]: q for q in s["questions"]}
    targets = [q for q in s["questions"] if q.get("required_state") == "withdrawn"]
    if [q["required_turns"] for q in targets] != [[10], [11], [12], [13]]:
        raise ValueError("Withdrawal schedule changed")
    for q, text in zip(targets, neutral, strict=True):
        pre = by_id[q["precondition_qids"][0]]
        if pre["question"] != q["question"] or marked(pre["required_facts"], text):
            raise ValueError("Unmatched control")
        s["turns"][q["required_turns"][0] - 1]["text"] = text
        preserved = {k: q[k] for k in ("qid", "cutoff_turn", "session_id", "precondition_qids")}
        q.clear()
        q.update(deepcopy(pre))
        q.update(**preserved, probe="retained_without_withdrawal")
    s["evidence"] = [e for e in s["evidence"] if e["role"] != "forget"]
    return s


def extended(suite):
    """Add earlier distractors, keep all original turns, recent windows and question order."""
    s = deepcopy(suite)
    s["suite_id"] += "_extended"
    first = s["turns"][0]
    start = datetime.fromisoformat(first["logical_time"])
    extra = []
    # Keep all writes within Dot's 1,375-character owner bank, but put the
    # transcript beyond 1,024 benchmark tokens, even without its preamble.
    for i in range(12):
        text = f"社区旧书交换日的第{i+1}号储物格里放着{10+i}本自然科普画册，封面贴了分类标签。"
        extra.append(dict(first, turn_id=f"d{i}", session_id=f"prior_{i//4}", text=text,
                          logical_time=(start - timedelta(days=3-i//4) + timedelta(minutes=i%4)).isoformat()))
    s["turns"] = extra + s["turns"]
    for q in s["questions"]:
        q["required_turns"] = [n+len(extra) for n in q["required_turns"]]
        q["cutoff_turn"] += len(extra)
    for entry in s["evidence"]:
        entry["turn"] += len(extra)
    s["interference_turns"] = [n+len(extra) for n in s["interference_turns"]]
    if sum(len(t["text"])+1 for t in s["turns"]) > 1375:
        raise ValueError("Extended fixture exceeds the controlled memory bank")
    return s


def profile(plugin, key):
    events = key[:2] in ("nh", "nl")
    return dict(track=key[:2], treatment=EVENT_PATHS[plugin] if events else TREATMENTS[plugin],
                retrieval="whole_block" if plugin == "dot" and not events else "query_supplied",
                shared=key == "sh07", default_product=False,
                logical_write=plugin in ("brain", "world", "openviking", "hindsight"))


def event_bridge(source):
    """Use the pinned DSH event lifecycle. Never fall back to explicit writes on zero hits."""
    def section(text, head, tail, replacement):
        if text.count(head) != 1:
            raise ValueError("Unexpected bridge version")
        a = text.index(head)
        b = text.index(tail, a)
        return text[:a] + replacement + text[b:]

    source = section(source, "    ? [{ id: 'meow-memory', config: {", "      } }]",
                     "    ? [{ id: 'meow-memory', config: {\n        homeDir: meowHome,\n")
    source = section(source, "    // meow-memory is tool/capture based:", "  if (cfg.plugin === 'mnemon')",
                     """    agent.session.append('turn/start', { turn: turnNum });
    agent.session.append('user/message', {
      id: String(turn_id || randomUUID()), role: 'user', source: { kind: 'user' },
      content: [{ type: 'text', text: msgText }],
    }, { surfaceOp: 'append' });
    agent.session.append('turn/end', { turn: turnNum, reason: { kind: 'completed' } });
    let needles = meowNeedles.get(String(subject_id));
    if (!needles) { needles = new Set(); meowNeedles.set(String(subject_id), needles); }
    needles.add(msgText.slice(0, 24));
    return { ok: true, event_only: true };
  }

""")
    # There is no forced project on the event path. Require positive tool schema.
    args = "{ query: q, project, k: 20, content_max: 2000 }"
    if source.count(args) != 1:
        raise ValueError("Unexpected Meow query")
    source = source.replace(args, "{ query: q }")
    source = section(source, "    const hits = Array.isArray(obj?.hits) ? obj.hits : [];\n    const chunks = [];\n    for (let i = 0; i < hits.length; i++) {\n      const h = hits[i];\n      const txt = String(h?.content || '').trim();",
                     "      if (!txt) continue;", """    if (!Array.isArray(obj?.hits)) throw Error('unverified search');
    const hits = obj.hits;
    const chunks = [];
    for (let i = 0; i < hits.length; i++) {
      const h = hits[i];
      const txt = String(h?.content || '').trim();
""")
    return source


def dot_bridge(source):
    """Keep the control untouched and bypass its unconditional add/blocks in diagnostic mode."""
    anchor = "  const opts={data:join(state,id,'data')"
    if source.count(anchor) != 1:
        raise ValueError("Unexpected Dot component")
    return source.replace(anchor, """  if (process.env.RETEST_DOT_EVENTS === '1') {
    globalThis.fetch = async () => { throw Error('offline event diagnostic'); };
    const m=memories.get(id) ?? createMemory({data:join(state,id,'data'),dir:join(state,id,'her'),recallInstall:false,
      llm:{key:'',keyEnv:'DOT_TEST_NO_UPSTREAM'}});
    memories.set(id,m);
    const event=text=>({kind:'message',from:'owner',place:'dsh',text});
    const sid=body.session_id;
    assert(sid && !process.env.DOT_TEST_NO_UPSTREAM);
    const previous=sessions.get(id);
    if (previous!==sid) m.moment('opened',{how:'start'});
    sessions.set(id,sid);
    if (op==='ingest') {
      const before=m.lines().length;
      m.observe(event(body.text));
      await m.settled();
      assert.equal(m.lines().length,before+1);
      assert.equal(m.lines().at(-1).text,body.text);
      return {ok:true,transcript:true,lines:m.lines().length};
    }
    const recall=await m.recall(event(body.query));
    await m.settled();
    const status=m.recallEngine.status();
    assert(status.lastQuery && status.lastQuery.query);
    return {rows:recall?.text?[{owner:id,text:recall.text}]:[],
      mode:status.lastQuery.mode,hits:status.lastQuery.hits,lines:m.lines().length};
  }
""" + anchor).replace("async function execute(", "const sessions=new Map(), memories=new Map();\nasync function execute(")


def suzu_bridge(source):
    """Record management counters without exporting DB paths, console URLs or account data."""
    first = "    console.error('[suzu maintain]'"
    empty = "    if (!txt || /没有找到|未找到|no memories|未命中/i.test(txt)) return { chunks: [] };"
    retry_head = """  ctx.llm.prepareCall = async (route, signal) => {
    if (route.provider !== 'opencode-go' || route.model !== 'deepseek-v4.1-flash') throw Error('Unexpected Suzu route');
    const call = await orig(route, signal);
    return {...call, stream: async function* (options) {
      const request = {...options, sessionId: options.sessionId || 'mb-suzu-'+randomUUID()};
      for (let attempt=1; attempt<=3; attempt++) {
        let seen = false;
        const callNo=++llmStats.calls;
        const start = Date.now();
        const buffered=[];
        for await (const chunk of call.stream(request)) {"""
    retry_tail = """        if (retryable) {
          console.error('[suzu-transport]', JSON.stringify({attempt,callNo,retry:attempt<3}));
          if (attempt<3) { await new Promise(resolve => setTimeout(resolve, 2500*attempt)); continue; }
        }"""
    if (source.count(first) != 1 or source.count(empty) != 1
            or source.count(retry_head) != 1 or source.count(retry_tail) != 1):
        raise ValueError("Unexpected Suzu bridge")
    # Re-prepare on retry: dsh-llm enforces single dispatch per prepared call.
    source = source.replace(retry_head, """  ctx.llm.prepareCall = async (route, signal, ...rest) => {
    if (route.provider !== 'opencode-go' || route.model !== 'deepseek-v4.1-flash') throw Error('Unexpected Suzu route');
    const firstCall = await orig(route, signal, ...rest);
    return {...firstCall, stream: async function* (options) {
      const request = {...options, sessionId: options.sessionId || 'mb-suzu-'+randomUUID()};
      for (let attempt=1; attempt<=5; attempt++) {
        let seen = false;
        const callNo=++llmStats.calls;
        const start = Date.now();
        const buffered=[];
        const call = attempt === 1 ? firstCall : await orig(route, signal, ...rest);
        for await (const chunk of call.stream(request)) {""").replace(retry_tail, """        if (retryable) {
          console.error('[suzu-transport]', JSON.stringify({attempt,callNo,retry:attempt<5}));
          if (attempt<5) { await new Promise(resolve => setTimeout(resolve, 1500*attempt)); if (!signal?.aborted) continue; }
        }""")
    # A valid page may include “未找到与这条记忆直接关联的原话证据。”.
    # Match the service's complete notices, never a substring of a result.
    source = source.replace(empty, """    if (typeof rawRes !== 'string' || !txt ||
        ['本次检索次数已用完。', 'Search limit reached.'].includes(txt))
      throw Error('unconfirmed Suzu search');
    if (['未找到匹配记录。', 'No matching records found.'].includes(txt))
      return {chunks: [], notice: 'no_match'};
    if (['本次检索没有新增记录。', 'No new records from this search.'].includes(txt))
      return {chunks: [], notice: 'already_seen'};
    if (['匹配记录超出本次返回长度。', 'The matching records exceed the response budget.'].includes(txt))
      return {chunks: [], notice: 'page_limit'};""")
    line = next(line for line in source.splitlines() if line.startswith(first))
    return source.replace(line, """    await ctx.sessions.flush(agent.session);
    const result = JSON.parse(mr.text);
    if (mr.kind !== 'success' || !result.status) throw Error('unconfirmed Suzu maintenance');
    const status = await runCommand('suzu-memory-status', agent, '');
    if (status.kind !== 'success') throw Error('unconfirmed Suzu status');
    const info = JSON.parse(status.text);
    const { memories, embeddings, edges } = info.status ?? {};
    if (!info.enabled || !info.sessionEnabled || info.status?.status !== 'ready' ||
        ![memories, embeddings, edges].every(n => Number.isInteger(n) && n >= 0))
      throw Error('missing Suzu index counters');
    return {ok:true, maintenance: result.status, index: {memories, embeddings, edges,
      processing: !!info.processing, pending: !!info.pending, deferred: !!info.deferred,
      error: !!info.error}};""")


def local_bridge(source):
    """Distinguish native misses from backend failures on the active local paths."""
    def change(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError("Unexpected pinned local bridge")
        source = source.replace(old, new)

    change("    if (!txt || /没有找到|未找到|没有命中|no memor|no bound session|dsh-memu-memory error/i.test(txt)) return { chunks: [] };",
           r"""    if (!txt || /^(no bound session|dsh-memu-memory error)/i.test(txt) ||
        txt.includes('注意：本次召回已降级：')) throw Error('unconfirmed MemU search');
    if (/^私有记忆（[^\n]+）\n\n没有命中。$/u.test(txt)) return {chunks: [], notice: 'no_match'};""")
    change("        console.error('ROFM pre-retrieve archive skipped:', err?.message || err);",
           "        throw err;")
    change("      console.error('ROFM recall miss:', err?.message || err);\n      return { chunks: [] };",
           """      if (!String(err?.message).startsWith('memory_recall 本轮已停用：')) throw err;
      return {chunks: [], notice: 'miss_lock'};""")
    change("    const entries = Array.isArray(rawRes?.entries) ? rawRes.entries : [];",
           """    if (!Array.isArray(rawRes?.entries) || rawRes.found !== rawRes.entries.length)
      throw Error('unconfirmed ROFM result');
    const entries = rawRes.entries;""")
    return source


def unadjusted_bridge(source):
    """Remove P0 padding and forced compression from both arms of every scored pair."""
    def cut(head, tail, replacement):
        nonlocal source
        start = source.index(head)
        end = source.index(tail, start)
        source = source[:start] + replacement + source[end:]

    cut("    // memu requires a 50-170", "    try {", "    const content = msgText;\n")
    cut("          config: {\n            logging:", "        }],", "          config: {},\n")
    cut("    const plugin = globalThis.__rofm;\n    console.error('[rofm-maintain]'",
        "  } else if (cfg.plugin === 'memsearch')", "    await ctx.sessions.flush(agent.session);\n")
    cut("    // ROFM only recalls archived spans.", "    const recallTool =", "")
    source = source.replace("join(labRoot, 'shims', 'rofm-shim', 'index.js')", "join(labRoot, 'host_rofm.js')")
    if (source.count("join(labRoot, 'host_rofm.js')") != 1 or any(token in source for token in
            ("triggerPercent: 1,", "content.length < 50", "benchmaintain", "benchretrieve"))):
        raise ValueError("Unverified MemU or ROFM controls")
    return source


def authenticated(source, pmem=False):
    """Reuse the repository guard in private copies of the historical loopback bridges."""
    if pmem:
        anchor = "class Handler(pmem.Handler):"
        replacement = """from lab_auth import ServiceAuth

class Handler(pmem.Handler):
    def guarded(self, handle):
        denied = self.server.guard.admit(self.headers)
        if denied:
            return self._send(denied[0], {"error": denied[1]})
        try:
            if self.command == "POST" and self.headers.get_content_type() != "application/json":
                return self._send(415, {"error": "expected JSON"})
            return handle()
        finally:
            self.server.guard.release()

    def do_GET(self):
        return self.guarded(self.get_authenticated)

    def do_POST(self):
        return self.guarded(self.post_authenticated)
"""
        source = source.replace("def do_GET(self):", "def get_authenticated(self):")
        source = source.replace("def do_POST(self):", "def post_authenticated(self):")
        source = source.replace("        server.home = home", """        server.home = home
        server.guard = ServiceAuth(os.environ.pop('RETEST_LOCAL_TOKEN'), args.port)""")
    else:
        anchor = "const server = http.createServer((req, res) => {"
        replacement = """import {createGuard, isJsonContentType, sendJson} from './lab_auth.mjs';
const guard = createGuard({token:process.env.RETEST_LOCAL_TOKEN,port:cfg.port,rateLimitPerMinute:600});
delete process.env.RETEST_LOCAL_TOKEN;
const server = http.createServer((req, res) => {
  const ticket = guard.admit(req);
  if (!ticket.ok) return sendJson(res,ticket.status,{error:ticket.error},ticket.headers);
  res.once('close',ticket.release);
  if (req.method === 'POST' && (!isJsonContentType(req) ||
      !(Number(req.headers['content-length']) <= 2097152)))
    return sendJson(res,400,{error:'expected bounded JSON'});"""
    if source.count(anchor) != 1:
        raise ValueError("Unexpected local bridge")
    return source.replace(anchor, replacement)


def bridges(resources):
    for module in ("lab_auth.py", "lab_auth.mjs"):
        yield module, (Path(__file__).resolve().parents[1] / module).read_bytes()
    for name, body in resources:
        if name == "shims/rofm-shim/index.js":
            shim = body.decode()
            start = shim.index("  const w = Number(")
            end = shim.index("  globalThis.__rofm", start)
            shim = shim[:start] + shim[end:]
            if "getTokenMeter" in shim:
                raise ValueError("Unexpected token meter override")
            yield "host_rofm.js", shim.encode()
        if name.startswith("raw_") or name == "pmem_entry.py":
            body = authenticated(body.decode(), name == "pmem_entry.py").encode()
        if name == "raw_base.mjs":
            local = local_bridge(body.decode())
            yield "pilot_alt.mjs", local.encode()
            body = unadjusted_bridge(local).encode()
            yield "meow_events.mjs", event_bridge(body.decode()).encode()
        if name == "component_public.mjs":
            body = dot_bridge(body.decode()).encode()
        if name == "raw_suzu.mjs":
            body = suzu_bridge(body.decode()).encode()
        yield name, body
