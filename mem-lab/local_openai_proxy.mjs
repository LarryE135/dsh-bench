// Local OpenAI-compatible endpoint using a separately configured DSH lab profile.
// The upstream revision cannot be inferred from a model alias.
import http from 'node:http';
import { join, resolve } from 'node:path';

function parseArgs(argv) {
  const out = { port: 18900, home: '', runtime: '0.3.0-rc.2', provider: 'opencode-go', model: 'deepseek-v4.1-flash', web: process.env.DSH_LAB_WEB, maxOutputTokens: 2048 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--port') out.port = Number(argv[++i]);
    else if (a === '--home') out.home = argv[++i];
    else if (a === '--runtime') out.runtime = argv[++i];
    else if (a === '--provider') out.provider = argv[++i];
    else if (a === '--model') out.model = argv[++i];
    else if (a === '--web') out.web = argv[++i];
    else if (a === '--max-output-tokens') out.maxOutputTokens = Number(argv[++i]);
  }
  return out;
}
const cfg = parseArgs(process.argv.slice(2));
process.env.DSH_T3_VERSION = cfg.runtime;
process.env.DSH_TELEMETRY_DISABLED = '1';
const { at, checkRuntime, isolatedHome, json, labRoot, loadProviders, runtime } = await import('./lab_paths.mjs');
cfg.home = isolatedHome(cfg.home || join(labRoot, 'homes', 'openai-proxy'));
cfg.web = resolve(cfg.web || join(cfg.home, 'profiles', 'web'));
process.env.DSH_HOME = cfg.home;
checkRuntime();
const load = at(runtime);
const [cli, host, llmMod] = await Promise.all([
  load('@deepseek-ai/dsh/profile-boot'),
  load('@deepseek-ai/dsh-app-boot'),
  load('@deepseek-ai/dsh-llm'),
]);
const profile = host.loadProfileDirectory('web', join(cfg.home, 'profiles', 'web'), cli.INSTALL_ANCHOR, { userLayer: false });
profile.patches.push(
  { id: 'acp', disabled: true },
  { id: 'tool-plugin-manager', disabled: true },
  { id: 'tool-pwsh', disabled: true }, { id: 'tool-bash', disabled: true },
  { id: 'tool-fs', disabled: true }, { id: 'tool-fs-search', disabled: true },
  { id: 'tool-web', disabled: true }, { id: 'tool-jobs', disabled: true },
  { id: 'llm-deepseek-account', disabled: true }, { id: 'llm-deepseek', disabled: true },
);
const { ctx, shutdown } = await cli.runProfile({
  environment: host.loadLayeredEnv('dsh', cfg.home),
  profile: 'web', args: [], patchFiles: [],
  resolvedProfile: { profile, installAnchor: cli.INSTALL_ANCHOR },
});
const { mountWebRoute } = await loadProviders();
const livePkg = json(join(cfg.web, 'package.json'));
await mountWebRoute(ctx, {
  web: cfg.web,
  bundles: livePkg.dsh?.profile?.bundles ?? [],
  config: () => undefined, disabled: () => false,
  provider: cfg.provider, model: cfg.model, pi: undefined,
});
const stats = { requests: 0, ok: 0, errors: 0, inputTokens: 0, outputTokens: 0 };

function textOf(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content.map(b => (b && typeof b === 'object' && b.type === 'text') ? String(b.text || '') : (typeof b === 'string' ? b : '')).filter(Boolean).join('\n');
}
function buildMessages(body) {
  const sys = [];
  const msgs = [];
  for (const m of Array.isArray(body.messages) ? body.messages : []) {
    const role = String(m?.role || 'user');
    const text = textOf(m?.content);
    const hasToolCalls = role === 'assistant' && Array.isArray(m?.tool_calls) && m.tool_calls.length > 0;
    if (!text && !hasToolCalls && role !== 'tool') continue;
    if (role === 'system' || role === 'developer') { sys.push(text); continue; }
    if (role === 'assistant') {
      const blocks = [];
      if (text) blocks.push({ type: 'text', text });
      if (Array.isArray(m.tool_calls)) {
        for (let i = 0; i < m.tool_calls.length; i++) {
          const tc = m.tool_calls[i] || {};
          const fn = tc.function || {};
          blocks.push({
            type: 'tool-call',
            id: String(tc.id || ('call_' + i)),
            name: String(fn.name || tc.name || ''),
            arguments: typeof fn.arguments === 'string' ? fn.arguments : JSON.stringify(fn.arguments ?? {}),
          });
        }
      }
      if (blocks.length) msgs.push(llmMod.createAssistantMessage({ content: blocks, source: { provider: cfg.provider, model: cfg.model } }));
    } else if (role === 'tool') {
      msgs.push(llmMod.createToolResultMessage({
        callId: String(m.tool_call_id || m.toolCallId || ''),
        content: [{ type: 'text', text: text || ' ' }],
        isError: m.is_error === true,
      }));
    } else {
      msgs.push(llmMod.createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'user' } }));
    }
  }
  return { sys: sys.join('\n\n'), msgs };
}

async function runCompletion(body, res) {
  const { sys, msgs } = buildMessages(body);
  if (!msgs.length) { res.writeHead(400, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ error: { message: 'no messages' } })); return; }
  const stream = body.stream === true;
  const req0 = {
    provider: cfg.provider, model: cfg.model, messages: msgs,
    ...(sys ? { system: sys } : {}),
    ...(Array.isArray(body.tools) && body.tools.length ? {
      tools: body.tools.map(t => ({
        name: String(t?.function?.name || t?.name || ''),
        description: String(t?.function?.description || t?.description || ''),
        parameters: t?.function?.parameters || t?.parameters || { type: 'object', properties: {} },
      })).filter(t => t.name),
    } : {}),
    ...(typeof body.temperature === 'number' ? { temperature: body.temperature } : {}),
    ...(typeof body.max_tokens === 'number' ? { maxTokens: Math.min(body.max_tokens, cfg.maxOutputTokens) } : {}),
    ...(Array.isArray(body.stop) ? { stop: body.stop } : (typeof body.stop === 'string' ? { stop: [body.stop] } : {})),
    signal: AbortSignal.timeout(120000),
  };
  stats.requests++;
  const t0 = Date.now();
  let text = '', usage = null, finishKind = 'stop';
  const toolCalls = new Map();
  const reqTools = Array.isArray(req0.tools) ? req0.tools.length : 0;
  if (stream) {
    res.writeHead(200, { 'Content-Type': 'text/event-stream; charset=utf-8', 'Cache-Control': 'no-cache', Connection: 'keep-alive' });
  }
  try {
    for await (const chunk of ctx.llm.stream(req0)) {
      if (chunk.type === 'text-delta') {
        text += chunk.text;
        if (stream) res.write('data: ' + JSON.stringify({ id: 'chatcmpl-local', object: 'chat.completion.chunk', created: Math.floor(Date.now()/1000), model: cfg.model, choices: [{ index: 0, delta: { content: chunk.text }, finish_reason: null }] }) + '\n\n');
      } else if (chunk.type === 'tool-call-delta') {
        let tc = toolCalls.get(chunk.index);
        if (!tc) { tc = { index: chunk.index, id: '', name: '', arguments: '', started: false, sentName: false }; toolCalls.set(chunk.index, tc); }
        if (chunk.id) tc.id = chunk.id;
        if (chunk.name) tc.name = chunk.name;
        if (chunk.argumentsDelta) tc.arguments += chunk.argumentsDelta;
        if (stream) {
          const fn = { arguments: chunk.argumentsDelta || '' };
          const deltaTc = { index: chunk.index, function: fn };
          if (!tc.started) { deltaTc.id = tc.id || ('call_' + chunk.index); deltaTc.type = 'function'; tc.started = true; }
          if (!tc.sentName && tc.name) { fn.name = tc.name; tc.sentName = true; }
          res.write('data: ' + JSON.stringify({ id: 'chatcmpl-local', object: 'chat.completion.chunk', created: Math.floor(Date.now()/1000), model: cfg.model, choices: [{ index: 0, delta: { tool_calls: [deltaTc] }, finish_reason: null }] }) + '\n\n');
        }
      } else if (chunk.type === 'usage') {
        usage = chunk.usage;
        stats.inputTokens += Number(chunk.usage?.inputTokens || 0);
        stats.outputTokens += Number(chunk.usage?.outputTokens || 0);
      } else if (chunk.type === 'finish') {
        finishKind = chunk.reason?.kind || 'stop';
        if (chunk.reason?.kind === 'error' || chunk.reason?.kind === 'aborted') {
          throw Object.assign(new Error('llm finish: ' + (chunk.reason?.failure?.message || chunk.reason?.kind)), { code: chunk.reason?.failure?.code || chunk.reason?.kind });
        }
      }
    }
  } catch (err) {
    stats.errors++;
    console.error('[proxy] error', err?.code || '', err?.message || err);
    if (stream) { res.write('data: ' + JSON.stringify({ error: { message: String(err?.message || err), code: err?.code || 'error' } }) + '\n\n'); res.end('data: [DONE]\n\n'); }
    else { res.writeHead(502, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ error: { message: String(err?.message || err), code: err?.code || 'error' } })); }
    return;
  }
  stats.ok++;
  const promptTokens = Number(usage?.inputTokens || 0);
  const completionTokens = Number(usage?.outputTokens || 0);
  const payload = {
    id: 'chatcmpl-local-' + Date.now(), object: 'chat.completion', created: Math.floor(Date.now()/1000),
    // This route knows the configured alias only. It cannot attest an upstream revision.
    model: cfg.model,
    choices: [{
      index: 0,
      message: {
        role: 'assistant',
        content: text || (toolCalls.size ? null : ''),
        ...(toolCalls.size ? { tool_calls: [...toolCalls.values()].sort((a, b) => a.index - b.index).map(tc => ({ id: tc.id || ('call_' + tc.index), type: 'function', function: { name: tc.name, arguments: tc.arguments } })) } : {}),
      },
      finish_reason: (toolCalls.size || finishKind === 'tool-calls') ? 'tool_calls' : (finishKind === 'max-tokens' ? 'length' : 'stop'),
    }],
    usage: { prompt_tokens: promptTokens, completion_tokens: completionTokens, total_tokens: promptTokens + completionTokens },
  };
  console.error('[proxy]', JSON.stringify({ ms: Date.now() - t0, model: cfg.model, in: promptTokens, out: completionTokens, finish: finishKind, stream, chars: text.length, reqTools, toolCalls: toolCalls.size }));
  if (stream) {
    res.write('data: ' + JSON.stringify({ id: payload.id, object: 'chat.completion.chunk', created: payload.created, model: cfg.model, choices: [{ index: 0, delta: {}, finish_reason: payload.choices[0].finish_reason }], usage: payload.usage }) + '\n\n');
    res.end('data: [DONE]\n\n');
  } else {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify(payload));
  }
}

const server = http.createServer((req, res) => {
  if (req.method === 'GET' && req.url === '/health') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ok: true, provider: cfg.provider, model: cfg.model, stats }));
    return;
  }
  if (req.method === 'GET' && req.url === '/v1/models') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ object: 'list', data: [{ id: cfg.model, object: 'model' }] }));
    return;
  }
  if (req.method !== 'POST' || !req.url.startsWith('/v1/chat/completions')) {
    res.writeHead(404, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ error: { message: 'not found' } }));
    return;
  }
  const bufs = [];
  req.on('data', d => bufs.push(d));
  req.on('end', () => {
    let body;
    try { body = JSON.parse(Buffer.concat(bufs).toString('utf8')); }
    catch { res.writeHead(400, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ error: { message: 'invalid json' } })); return; }
    runCompletion(body, res).catch(err => {
      try { res.writeHead(500, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ error: { message: String(err?.message || err) } })); } catch {}
    });
  });
});
server.listen(cfg.port, '127.0.0.1', () => {
  console.log(JSON.stringify({ ready: true, url: 'http://127.0.0.1:' + cfg.port, provider: cfg.provider, model: cfg.model }));
});
const stop = async () => { try { server.close(); } catch {} try { await shutdown.shutdown(0); } catch {} process.exit(0); };
process.on('SIGINT', stop);
process.on('SIGTERM', stop);
