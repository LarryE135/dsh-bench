// MemOS bridge supervisor: /reset stops the child (releasing SQLite), deletes
// the store, starts a fresh child, then proxies the request. The child itself
// is the normal dsh_mem_bridge.mjs --plugin memos.
import http from 'node:http';
import { spawn } from 'node:child_process';
import { closeSync, mkdirSync, openSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

import { isolatedHome, labRoot as ROOT } from './lab_paths.mjs';

const NODE = process.execPath;
const HOME = isolatedHome(join(ROOT, 'homes', 'pilot-memos01c'));
mkdirSync(join(ROOT, 'runs'), { recursive: true });
const DATA = join(HOME, 'memos-plugin');
const PORT = 19318;
const CHILD_PORT = 19319;
const LOG = join(ROOT, 'runs', 'memos-supervisor-child.log');
let child = null;
let stopping = false;
let ready = Promise.resolve();

function log(line) { process.stderr.write('[supervisor] ' + line + '\n'); }

async function waitHealth(timeoutMs = 30000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try {
      const r = await fetch('http://127.0.0.1:' + CHILD_PORT + '/health');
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
  child = spawn(NODE, [join(ROOT, 'dsh_mem_bridge.mjs'), '--plugin', 'memos', '--home', HOME, '--port', String(CHILD_PORT), '--runtime', '0.1.7-rc.1'], {
    cwd: ROOT,
    env: { ...process.env, DSH_T3_VERSION: '0.1.7-rc.1' },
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
  const r = await fetch(url, { method: req.method, headers: { 'content-type': req.headers['content-type'] || 'application/json' }, body: body.length ? body : undefined });
  const text = await r.text();
  res.writeHead(r.status, { 'content-type': r.headers.get('content-type') || 'application/json; charset=utf-8' });
  res.end(text);
}

const server = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const c of req) chunks.push(c);
  const body = Buffer.concat(chunks);
  try {
    await ready;
    if (req.method === 'POST' && req.url === '/reset') {
      const out = await reset();
      res.writeHead(200, { 'content-type': 'application/json; charset=utf-8' });
      res.end(JSON.stringify(out));
      return;
    }
    await proxy(req, res, body);
  } catch (err) {
    log('request error ' + (err?.stack || err));
    if (!res.headersSent) res.writeHead(500, { 'content-type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: false, error: String(err?.message || err) }));
  }
});

server.listen(PORT, '127.0.0.1', async () => {
  log('listening on ' + PORT);
  ready = startChild();
  try { await ready; } catch (err) { log('startup failed: ' + (err?.stack || err)); }
});

for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, async () => { await stopChild(); process.exit(0); });
