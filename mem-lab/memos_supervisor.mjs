// MemOS bridge supervisor: /reset stops the child (releasing SQLite), deletes
// the store, starts a fresh child, then proxies the request. The child itself
// is the normal dsh_mem_bridge.mjs --plugin memos. Like every lab service the
// supervisor requires a bearer token and validates Host/Origin/Content-Type,
// body size, rate and concurrency on every request.
import http from 'node:http';
import { spawn } from 'node:child_process';
import { closeSync, mkdirSync, openSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { isolatedHome, labRoot as ROOT } from './lab_paths.mjs';
import { provisionServiceToken, createGuard, readJsonBody, isJsonContentType, sendJson, bodyErrorStatus } from './lab_auth.mjs';

const NODE = process.execPath;
function parseArgs(argv) {
  const out = { port: 19318, childPort: 19319, tokenFile: '', allowOrigins: [], maxBodyBytes: 2 * 1024 * 1024, maxConcurrent: 4, rateLimitPerMinute: 300 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--port') out.port = Number(argv[++i]);
    else if (a === '--child-port') out.childPort = Number(argv[++i]);
    else if (a === '--token-file') out.tokenFile = argv[++i];
    else if (a === '--allow-origin') out.allowOrigins.push(argv[++i]);
    else if (a === '--max-body-bytes') out.maxBodyBytes = Number(argv[++i]);
    else if (a === '--max-concurrent') out.maxConcurrent = Number(argv[++i]);
    else if (a === '--rate-limit') out.rateLimitPerMinute = Number(argv[++i]);
  }
  for (const k of ['port', 'childPort']) if (!Number.isInteger(out[k]) || out[k] < 1 || out[k] > 65535) throw Error('Invalid --' + k);
  if (!Number.isFinite(out.maxBodyBytes) || out.maxBodyBytes < 1024) throw Error('Invalid --max-body-bytes');
  if (!Number.isInteger(out.maxConcurrent) || out.maxConcurrent < 1) throw Error('Invalid --max-concurrent');
  if (!Number.isInteger(out.rateLimitPerMinute) || out.rateLimitPerMinute < 1) throw Error('Invalid --rate-limit');
  return out;
}
const cfg = parseArgs(process.argv.slice(2));
const HOME = isolatedHome(join(ROOT, 'homes', 'pilot-memos01c'));
mkdirSync(join(ROOT, 'runs'), { recursive: true });
const DATA = join(HOME, 'memos-plugin');
const PORT = cfg.port;
const CHILD_PORT = cfg.childPort;
const LOG = join(ROOT, 'runs', 'memos-supervisor-child.log');
const tokenInfo = provisionServiceToken({
  tokenFile: cfg.tokenFile, envToken: 'MEM_LAB_SUPERVISOR_TOKEN', envTokenFile: 'MEM_LAB_SUPERVISOR_TOKEN_FILE',
  defaultFile: join(ROOT, 'runs', `memos-supervisor-${PORT}.token`), service: 'memos-supervisor',
});
const guard = createGuard({
  token: tokenInfo.token, port: PORT, allowedOrigins: cfg.allowOrigins,
  maxConcurrent: cfg.maxConcurrent, rateLimitPerMinute: cfg.rateLimitPerMinute,
});
const AUTH = { Authorization: `Bearer ${tokenInfo.token}` };
let child = null;
let stopping = false;
let ready = Promise.resolve();
let opQueue = Promise.resolve();
function serial(fn) {
  const next = opQueue.then(fn, fn);
  opQueue = next.then(() => {}, () => {});
  return next;
}

function log(line) { process.stderr.write('[supervisor] ' + line + '\n'); }

async function waitHealth(timeoutMs = 30000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try {
      const r = await fetch('http://127.0.0.1:' + CHILD_PORT + '/health', { headers: AUTH });
      if (r.ok) return true;
    } catch {}
    await new Promise(r => setTimeout(r, 300));
  }
  return false;
}

async function waitMemos(timeoutMs = 30000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try {
      const r = await fetch('http://127.0.0.1:18801/api/v1/health');
      if (r.ok) return true;
    } catch {}
    await new Promise(r => setTimeout(r, 300));
  }
  return false;
}

async function startChild() {
  if (child) return;
  const fd = openSync(LOG, 'a');
  child = spawn(NODE, [join(ROOT, 'dsh_mem_bridge.mjs'), '--plugin', 'memos', '--home', HOME, '--port', String(CHILD_PORT), '--runtime', '0.1.7-rc.1',
    '--token-file', tokenInfo.tokenFile], {
    cwd: ROOT,
    env: { ...process.env, DSH_T3_VERSION: '0.1.7-rc.1', MEM_LAB_BRIDGE_TOKEN: tokenInfo.token },
    stdio: ['ignore', fd, fd],
    windowsHide: true,
  });
  closeSync(fd);
  child.on('exit', (code, signal) => { log('child exit code=' + code + ' signal=' + signal); child = null; });
  const ok = await waitHealth();
  if (!ok) throw new Error('child did not become healthy');
  const memosOk = await waitMemos();
  if (!memosOk) throw new Error('MemOS HTTP 18801 did not become healthy');
  log('child ready on ' + CHILD_PORT);
}

async function stopChild() {
  if (!child) return;
  stopping = true;
  const c = child;
  child = null;
  try { c.kill('SIGKILL'); } catch {}
  await new Promise(resolve => {
    if (c.exitCode !== null) return resolve();
    const timer = setTimeout(resolve, 5000);
    c.once('exit', () => { clearTimeout(timer); resolve(); });
  });
  stopping = false;
  await new Promise(r => setTimeout(r, 500));
}

async function reset() {
  log('reset: stopping child');
  await stopChild();
  rmSync(DATA, { recursive: true, force: true, maxRetries: 8, retryDelay: 300 });
  mkdirSync(DATA, { recursive: true });
  writeFileSync(join(DATA, 'config.yaml'), 'algorithm:\n  lightweightMemory:\n    enabled: false\nretrieval:\n  llmFilterEnabled: false\nembedding:\n  maxInputTokens: 1024\n');
  log('reset: store removed, starting child');
  ready = startChild();
  await ready;
  return { ok: true };
}

async function proxy(req, res, body) {
  const url = 'http://127.0.0.1:' + CHILD_PORT + req.url;
  // Re-authenticate to the child with its bearer token; never forward the
  // caller's Origin/Host or other untrusted headers.
  const headers = { 'content-type': 'application/json', ...AUTH };
  const r = await fetch(url, { method: req.method, headers, body: body.length ? body : undefined });
  const text = await r.text();
  res.writeHead(r.status, { 'content-type': r.headers.get('content-type') || 'application/json; charset=utf-8', 'cache-control': 'no-store' });
  res.end(text);
}

const server = http.createServer((req, res) => {
  const gate = guard.admit(req);
  if (!gate.ok) {
    sendJson(res, gate.status, { ok: false, error: gate.error }, gate.headers || {});
    return;
  }
  res.once('close', gate.release);
  const target = String(req.url || '');
  const isPost = req.method === 'POST';
  if (!isPost && req.method !== 'GET') {
    sendJson(res, 405, { ok: false, error: 'method_not_allowed' }, { Allow: 'GET, POST' });
    return;
  }
  if (isPost && target !== '/reset' && target !== '/ingest' && target !== '/maintain' && target !== '/retrieve' && target !== '/snapshot') {
    req.resume();
    sendJson(res, 404, { ok: false, error: 'not_found' });
    return;
  }
  if (isPost && !isJsonContentType(req)) {
    req.resume();
    sendJson(res, 415, { ok: false, error: 'require_application_json' }, { Accept: 'application/json' });
    return;
  }
  const prepare = isPost ? readJsonBody(req, cfg.maxBodyBytes).then((result) => {
    if (result.error) { sendJson(res, bodyErrorStatus(result.error), { ok: false, error: result.error }); return null; }
    return Buffer.from(JSON.stringify(result.value));
  }) : Promise.resolve(Buffer.alloc(0));
  prepare.then((body) => {
    if (!body) return;
    serial(async () => {
      try {
        await ready;
        if (isPost && target === '/reset') {
          const out = await reset();
          sendJson(res, 200, out);
          return;
        }
        await proxy(req, res, body);
      } catch (err) {
        log('request error ' + (err?.stack || err?.message || err));
        if (!res.headersSent) sendJson(res, 500, { ok: false, error: String(err?.message || err) });
        else { try { res.end(); } catch {} }
      }
    });
  }).catch((err) => {
    log('request error ' + (err?.stack || err?.message || err));
    if (!res.headersSent) sendJson(res, 400, { ok: false, error: String(err?.message || err) });
  });
});

server.listen(PORT, '127.0.0.1', async () => {
  console.log(JSON.stringify({ ready: true, url: 'http://127.0.0.1:' + PORT, token: tokenInfo.token, token_file: tokenInfo.tokenFile }));
  log('listening on ' + PORT + ' token_file=' + tokenInfo.tokenFile);
  ready = startChild();
  try { await ready; } catch (err) { log('startup failed: ' + (err?.stack || err)); }
});

for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, async () => { await stopChild(); process.exit(0); });
