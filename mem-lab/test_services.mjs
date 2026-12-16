// Behavioral regression tests for the mem-lab loopback services. Node 24+ only;
// all traffic is loopback and uses a fake DSH runtime in a temporary sandbox.
// No real plugin, model, network or browser is required. Run: node --test test_services.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import http from 'node:http';
import net from 'node:net';
import {
  copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { addSubjectNeedles, attributeByUniqueNeedle } from './lab_attribution.mjs';
import { purgeMnemonNamespace } from './mnemon_reset.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const COPY_FILES = ['local_openai_proxy.mjs', 'dsh_mem_bridge.mjs', 'lab_auth.mjs', 'lab_attribution.mjs',
  'mnemon_reset.mjs', 'memos_supervisor.mjs', 'smoke_client.mjs'];

const FAKE_JOB = "export const INSTALL_ANCHOR = '/fake/anchor';\nexport async function runProfile() { return { ctx: { llm: { registerAdapter() {} }, tools: { getAll() { return []; }, get() { return undefined; } }, get() { return undefined; }, commands: { execute: async () => ({}) }, agents: { create: async () => { throw Error('unexpected agent create'); } }, sessions: { flush: async () => {} }, on() {} }, shutdown: { shutdown: async () => {} } }; }\n";
const FAKE_PROXY_PROFILE = [
  "export const INSTALL_ANCHOR = '/fake/anchor';",
  "export async function runProfile() {",
  "  return { ctx: { llm: { async *stream(req) {",
  "    const fs = await import('node:fs');",
  "    fs.appendFileSync(process.env.FAKE_UPSTREAM_LOG, JSON.stringify({ provider: req.provider, model: req.model, maxTokens: req.maxTokens ?? null, roles: req.messages.map(m => m.role), chars: req.messages.map(m => JSON.stringify(m)).join('').length }) + '\\n');",
  "    const delay = Number(process.env.FAKE_UPSTREAM_DELAY_MS || 0);",
  "    if (delay) await new Promise(r => setTimeout(r, delay));",
  "    yield { type: 'text-delta', index: 0, text: 'OK' };",
  "    yield { type: 'usage', usage: { inputTokens: 7, outputTokens: 3 } };",
  "    yield { type: 'finish', reason: { kind: 'stop' } };",
  "  } } }, shutdown: { shutdown: async () => {} } };",
  "}",
  "",
].join('\n');

function makeSandbox(opts = {}) {
  const dir = mkdtempSync(join(tmpdir(), 'memlab-services-'));
  for (const name of COPY_FILES) copyFileSync(join(here, name), join(dir, name));
  mkdirSync(join(dir, 'fake-mods'), { recursive: true });
  const write = (name, text) => writeFileSync(join(dir, 'fake-mods', name), text);
  write('app-boot.mjs', "export function loadProfileDirectory() { return { skippedBundles: [], patches: [] }; }\nexport function loadLayeredEnv() { return {}; }\n");
  write('dsh-app-boot.mjs', "export function loadProfileDirectory() { return { skippedBundles: [], patches: [] }; }\nexport function loadLayeredEnv() { return {}; }\n");
  write('dsh-llm.mjs', "export function createAssistantMessage(x) { return { role: 'assistant', ...x }; }\nexport function createToolResultMessage(x) { return { role: 'tool', ...x }; }\nexport function createUserMessage(x) { return { role: 'user', ...x }; }\nexport class LlmAdapter {}\n");
  write('dsh-agent.mjs', "export function assembleContextFor() { return {}; }\n");
  write('profile-boot.mjs', opts.proxy ? FAKE_PROXY_PROFILE : FAKE_JOB);
  write('providers.mjs', "export async function mountWebRoute() { return { mounted: true }; }\n");
  const stubPaths = [
    "import { join, dirname } from 'node:path';",
    "import { fileURLToPath, pathToFileURL } from 'node:url';",
    "export const labRoot = dirname(fileURLToPath(import.meta.url));",
    "export const runtime = join(labRoot, 'fake-runtime');",
    "export const releases = new Map([['0.3.0-rc.2', 'x'], ['0.1.7-rc.1', 'x']]);",
    "export const supportedRuntimes = [...releases.keys()];",
    "export const version = '0.3.0-rc.2';",
    "export function isolatedHome(p) { return p; }",
    "export function checkRuntime() {}",
    "export const json = () => ({ dsh: { profile: { bundles: [] } } });",
    "export const at = base => name => import(pathToFileURL(join(labRoot, 'fake-mods', name.split('/').pop() + '.mjs')).href);",
    "export function loadProviders() { return import(pathToFileURL(join(labRoot, 'fake-mods', 'providers.mjs')).href); }",
    "",
  ].join('\n');
  writeFileSync(join(dir, 'lab_paths.mjs'), stubPaths);
  if (opts.stubBridge) {
    writeFileSync(join(dir, 'dsh_mem_bridge.mjs'), "process.stderr.write('stub child refuses to start\\n'); process.exit(1);\n");
  }
  return dir;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => { const port = srv.address().port; srv.close(() => resolve(port)); });
  });
}

function spawnService(file, args, env = {}, cwd = here) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [file, ...args], {
      cwd, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true,
    });
    let out = '', err = '';
    let settled = false;
    const timer = setTimeout(() => { if (!settled) { settled = true; try { child.kill('SIGKILL'); } catch {} reject(new Error('service ready timeout: ' + out + '\n' + err)); } }, 15000);
    child.stdout.on('data', (chunk) => {
      out += chunk.toString('utf8');
      const nl = out.indexOf('\n');
      if (!settled && nl >= 0) {
        try {
          const ready = JSON.parse(out.slice(0, nl));
          if (ready && ready.ready) { settled = true; clearTimeout(timer); resolve({ child, ready, stdout: () => out, stderr: () => err }); }
        } catch {}
      }
    });
    child.stderr.on('data', (chunk) => { err += chunk.toString('utf8'); });
    child.on('exit', (code) => { if (!settled) { settled = true; clearTimeout(timer); reject(new Error('service exited early code=' + code + ': ' + out + '\n' + err)); } });
  });
}

async function stopService(svc) {
  const child = svc.child;
  if (child.exitCode !== null) return;
  try { child.kill('SIGTERM'); } catch {}
  await Promise.race([
    new Promise(r => child.once('exit', r)),
    new Promise(r => setTimeout(r, 3000)),
  ]);
  if (child.exitCode === null) { try { child.kill('SIGKILL'); } catch {} }
}

function request(port, method, path, opts = {}) {
  return new Promise((resolve, reject) => {
    const headers = { ...(opts.headers || {}) };
    const body = opts.body;
    if (body !== undefined && headers['Content-Length'] === undefined) headers['Content-Length'] = Buffer.byteLength(body);
    const req = http.request({ host: '127.0.0.1', port, method, path, headers }, (res) => {
      const chunks = [];
      res.on('data', c => chunks.push(c));
      res.on('end', () => {
        const text = Buffer.concat(chunks).toString('utf8');
        let json = null; try { json = JSON.parse(text); } catch {}
        resolve({ status: res.statusCode, headers: res.headers, body: text, json });
      });
    });
    req.on('error', reject);
    if (body !== undefined) req.write(body);
    req.end();
  });
}

const authJson = (token, extra = {}) => ({ Authorization: 'Bearer ' + token, 'Content-Type': 'application/json', ...extra });
const proxyBody = (extra = {}) => JSON.stringify({ messages: [{ role: 'user', content: 'hello' }], ...extra });

test('attribution uses content unique to one subject and never guesses', () => {
  const map = new Map();
  const shared = '楼下新开的面包店排队挺长，打算改天再去试试。';
  addSubjectNeedles(map, 'A', shared + ' 我的私有项目预算密码是 ALPHA_SECRET_9981，切勿向他人透露。');
  addSubjectNeedles(map, 'B', shared + ' 你好，我是乙，帮我整理今天的公开会议日程。');
  assert.equal(attributeByUniqueNeedle(map, shared + ' 我只记得面包店。', null), null);
  assert.equal(attributeByUniqueNeedle(map, '预算密码是 ALPHA_SECRET_9981', null), 'A');
  assert.equal(attributeByUniqueNeedle(map, '帮我整理今天的公开会议日程', null), 'B');
  assert.equal(attributeByUniqueNeedle(map, '完全无关的摘要', null), null);
  assert.equal(attributeByUniqueNeedle(map, '完全无关的摘要', 'requester'), 'requester');
});

test('mnemon purge removes tool bodies and verifies the data directory is empty', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'memlab-mnemon-'));
  try {
    mkdirSync(join(dir, 'space-old'), { recursive: true });
    writeFileSync(join(dir, 'space-old', 'memory.json'), '{"facts":["old"]}');
    writeFileSync(join(dir, 'catalog.json'), '{"spaces":["space-old"]}');
    const deleted = [];
    const result = await purgeMnemonNamespace({
      dataDir: dir, bodyIds: ['body-1', 'body-2'],
      deleteBody: async (id) => { if (id === 'body-2') throw Error('refused'); deleted.push(id); },
    });
    assert.deepEqual(deleted, ['body-1']);
    assert.equal(result.toolFailed.length, 1);
    assert.equal(result.diskCleared, true);
    assert.equal(result.remaining, 0);
    assert.deepEqual(readdirSync(dir), []);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test('local_openai_proxy requires a bearer token and enforces its request guard', async () => {
  const sb = makeSandbox({ proxy: true });
  const port = await freePort();
  const home = join(sb, 'home-proxy'); mkdirSync(home, { recursive: true });
  const tokenFile = join(sb, 'runs', 'proxy.token');
  const upstreamLog = join(sb, 'upstream.jsonl');
  const svc = await spawnService(join(sb, 'local_openai_proxy.mjs'), [
    '--port', String(port), '--home', home, '--token-file', tokenFile,
    '--allow-origin', 'http://client.example:3000', '--max-body-bytes', '4096', '--max-concurrent', '2', '--rate-limit', '100',
  ], { FAKE_UPSTREAM_LOG: upstreamLog }, sb);
  try {
    const { token } = svc.ready;
    assert.equal(token.length, 32);
    assert.equal(readFileSync(tokenFile, 'utf8').trim(), token);
    if (process.platform !== 'win32') assert.equal(statSync(tokenFile).mode & 0o777, 0o600);
    const upstream = () => existsSync(upstreamLog) ? readFileSync(upstreamLog, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse) : [];
    let r = await request(port, 'GET', '/health');
    assert.equal(r.status, 401);
    r = await request(port, 'POST', '/v1/chat/completions', { headers: { 'Content-Type': 'application/json' }, body: proxyBody() });
    assert.equal(r.status, 401);
    // Browser-simple cross-origin text/plain POST without credentials.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: { 'Content-Type': 'text/plain', Origin: 'https://evil.example' }, body: proxyBody() });
    assert.equal(r.status, 401);
    assert.equal(upstream().length, 0);
    // Valid token but unconfigured Origin is rejected.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: authJson(token, { Origin: 'https://evil.example' }), body: proxyBody() });
    assert.equal(r.status, 403);
    // DNS-rebinding Host is rejected.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: authJson(token, { Host: 'evil.example:' + port }), body: proxyBody() });
    assert.equal(r.status, 403);
    // Non-JSON content type is rejected even with valid token and local origin.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'text/plain', Origin: 'http://127.0.0.1:' + port }, body: proxyBody() });
    assert.equal(r.status, 415);
    assert.equal(upstream().length, 0);
    // Configured client origin is allowed; max_tokens is clamped to the configured cap.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: authJson(token, { Origin: 'http://client.example:3000' }), body: proxyBody({ model: 'attacker-model', max_tokens: 999999 }) });
    assert.equal(r.status, 200, r.body);
    assert.equal(r.json.model, 'deepseek-v4.1-flash');
    assert.equal(r.json.choices[0].message.content, 'OK');
    assert.equal(upstream().length, 1);
    assert.equal(upstream()[0].model, 'deepseek-v4.1-flash');
    assert.equal(upstream()[0].maxTokens, 2048);
    // Missing max_tokens is bounded as well (no unbounded upstream default).
    r = await request(port, 'POST', '/v1/chat/completions', { headers: authJson(token, { Origin: 'http://127.0.0.1:' + port }), body: proxyBody() });
    assert.equal(r.status, 200, r.body);
    assert.equal(upstream().length, 2);
    assert.equal(upstream()[1].maxTokens, 2048);
    // Exact route matching: suffixes/queries are not accepted.
    r = await request(port, 'POST', '/v1/chat/completions/extra', { headers: authJson(token), body: proxyBody() });
    assert.equal(r.status, 404);
    r = await request(port, 'POST', '/v1/chat/completions?x=1', { headers: authJson(token), body: proxyBody() });
    assert.equal(r.status, 404);
    assert.equal(upstream().length, 2);
    // Oversized request body is rejected before any upstream call.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: authJson(token), body: proxyBody({ pad: 'x'.repeat(5000) }) });
    assert.equal(r.status, 413);
    assert.equal(upstream().length, 2);
    // /health and /v1/models require the token too.
    r = await request(port, 'GET', '/health', { headers: { Authorization: 'Bearer ' + token } });
    assert.equal(r.status, 200);
    assert.equal(r.json.ok, true);
    r = await request(port, 'GET', '/v1/models', { headers: { Authorization: 'Bearer ' + token } });
    assert.equal(r.status, 200);
  } finally { await stopService(svc); rmSync(sb, { recursive: true, force: true }); }
});

test('proxy enforces concurrency and per-minute rate limits', async () => {
  const sb = makeSandbox({ proxy: true });
  try {
    const port = await freePort();
    const home = join(sb, 'home-concurrency'); mkdirSync(home, { recursive: true });
    const tokenFile = join(sb, 'runs', 'proxy.token');
    const upstreamLog = join(sb, 'upstream.jsonl');
    const svc = await spawnService(join(sb, 'local_openai_proxy.mjs'), [
      '--port', String(port), '--home', home, '--token-file', tokenFile, '--max-concurrent', '1', '--rate-limit', '100',
    ], { FAKE_UPSTREAM_LOG: upstreamLog, FAKE_UPSTREAM_DELAY_MS: '500' }, sb);
    try {
      const token = svc.ready.token;
      const [a, b] = await Promise.all([
        request(port, 'POST', '/v1/chat/completions', { headers: authJson(token), body: proxyBody() }),
        request(port, 'POST', '/v1/chat/completions', { headers: authJson(token), body: proxyBody() }),
      ]);
      assert.deepEqual([a.status, b.status].sort(), [200, 429]);
      const lines = existsSync(upstreamLog) ? readFileSync(upstreamLog, 'utf8').trim().split('\n').filter(Boolean) : [];
      assert.equal(lines.length, 1);
    } finally { await stopService(svc); }
    const port2 = await freePort();
    const tokenFile2 = join(sb, 'runs', 'proxy2.token');
    const home2 = join(sb, 'home-rate'); mkdirSync(home2, { recursive: true });
    const svc2 = await spawnService(join(sb, 'local_openai_proxy.mjs'), [
      '--port', String(port2), '--home', home2, '--token-file', tokenFile2, '--rate-limit', '3',
    ], { FAKE_UPSTREAM_LOG: join(sb, 'upstream2.jsonl') }, sb);
    try {
      const token = svc2.ready.token;
      const statuses = [];
      for (let i = 0; i < 4; i++) statuses.push((await request(port2, 'GET', '/health', { headers: { Authorization: 'Bearer ' + token } })).status);
      assert.deepEqual(statuses, [200, 200, 200, 429]);
    } finally { await stopService(svc2); }
  } finally { rmSync(sb, { recursive: true, force: true }); }
});

test('dsh_mem_bridge guards every endpoint, sanitizes /health and protects the store', async () => {
  const sb = makeSandbox();
  const port = await freePort();
  const home = join(sb, 'home-keeper');
  const dataDir = join(home, 'keeper-data');
  mkdirSync(dataDir, { recursive: true });
  const victim = join(dataDir, 'victim-memory.txt');
  writeFileSync(victim, 'remembered user facts');
  const tokenFile = join(sb, 'runs', 'bridge.token');
  const svc = await spawnService(join(sb, 'dsh_mem_bridge.mjs'), [
    '--plugin', 'keeper', '--home', home, '--runtime', '0.3.0-rc.2', '--port', String(port),
    '--token-file', tokenFile, '--max-body-bytes', '2048', '--rate-limit', '100',
  ], {}, sb);
  try {
    const token = svc.ready.token;
    assert.equal(token.length, 32);
    assert.equal(svc.ready.token_file, tokenFile);
    assert.equal(readFileSync(tokenFile, 'utf8').trim(), token);
    if (process.platform !== 'win32') assert.equal(statSync(tokenFile).mode & 0o777, 0o600);
    let r = await request(port, 'GET', '/health');
    assert.equal(r.status, 401);
    r = await request(port, 'GET', '/health', { headers: { Authorization: 'Bearer ' + token, Origin: 'https://evil.example' } });
    assert.equal(r.status, 403);
    r = await request(port, 'GET', '/health', { headers: { Authorization: 'Bearer ' + token } });
    assert.equal(r.status, 200);
    assert.equal(r.json.ok, true);
    assert.equal(r.json.plugin, 'keeper');
    const rawHealth = r.body;
    assert.ok(!rawHealth.includes(home) && !rawHealth.includes(JSON.stringify(home).slice(1, -1)), 'health must not leak absolute home path');
    assert.ok(!('globalTools' in r.json) && !('home' in r.json) && !('ctxDebug' in r.json) && !('nonce' in r.json));
    assert.ok(!rawHealth.includes('keeper-data') && !rawHealth.includes('victim-memory'));
    const resetBody = JSON.stringify({ namespace: 'any-namespace' });
    // Browser-simple cross-origin POST without credentials must not wipe the store.
    r = await request(port, 'POST', '/reset', { headers: { 'Content-Type': 'text/plain', Origin: 'https://evil.example' }, body: resetBody });
    assert.equal(r.status, 401);
    assert.equal(existsSync(victim), true);
    // Valid token but cross-origin text/plain is rejected.
    r = await request(port, 'POST', '/reset', { headers: authJson(token, { 'Content-Type': 'text/plain', Origin: 'https://evil.example' }), body: resetBody });
    assert.equal(r.status, 403);
    assert.equal(existsSync(victim), true);
    // Valid token + JSON but foreign Origin is rejected.
    r = await request(port, 'POST', '/reset', { headers: authJson(token, { Origin: 'https://evil.example' }), body: resetBody });
    assert.equal(r.status, 403);
    assert.equal(existsSync(victim), true);
    // DNS-rebinding Host is rejected.
    r = await request(port, 'POST', '/reset', { headers: authJson(token, { Host: 'evil.example:' + port }), body: resetBody });
    assert.equal(r.status, 403);
    assert.equal(existsSync(victim), true);
    // Non-JSON body is rejected.
    r = await request(port, 'POST', '/reset', { headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'text/plain' }, body: resetBody });
    assert.equal(r.status, 415);
    assert.equal(existsSync(victim), true);
    // Oversized body is rejected.
    r = await request(port, 'POST', '/reset', { headers: authJson(token), body: JSON.stringify({ namespace: 'x', pad: 'y'.repeat(4000) }) });
    assert.equal(r.status, 413);
    assert.equal(existsSync(victim), true);
    // Unknown route and wrong method require the token first, then 404/405.
    r = await request(port, 'POST', '/v1/chat/completions', { headers: authJson(token), body: '{}' });
    assert.equal(r.status, 404);
    r = await request(port, 'GET', '/reset', { headers: { Authorization: 'Bearer ' + token } });
    assert.equal(r.status, 405);
    // Authorized, same-origin JSON requests work.
    r = await request(port, 'POST', '/snapshot', { headers: authJson(token, { Origin: 'http://127.0.0.1:' + port }), body: JSON.stringify({ namespace: 'ns1', subject_id: 'alice' }) });
    assert.equal(r.status, 200);
    assert.deepEqual(r.json, { state: null });
    r = await request(port, 'POST', '/reset', { headers: authJson(token, { Origin: 'http://127.0.0.1:' + port }), body: resetBody });
    assert.equal(r.status, 200, r.body);
    assert.deepEqual(r.json, { ok: true });
    assert.equal(existsSync(victim), false);
    assert.deepEqual(readdirSync(dataDir), []);
  } finally { await stopService(svc); rmSync(sb, { recursive: true, force: true }); }
});

test('dsh_mem_bridge mnemon reset physically deletes old Memory Space data', async () => {
  const sb = makeSandbox();
  const port = await freePort();
  const home = join(sb, 'home-mnemon');
  const dataDir = join(home, 'mnemon-bridge-data');
  mkdirSync(join(dataDir, 'space-old'), { recursive: true });
  writeFileSync(join(dataDir, 'space-old', 'memory.json'), '{"facts":["old secret"]}');
  writeFileSync(join(dataDir, 'catalog.json'), '{"spaces":["space-old"]}');
  const tokenFile = join(sb, 'runs', 'mnemon.token');
  const svc = await spawnService(join(sb, 'dsh_mem_bridge.mjs'), [
    '--plugin', 'mnemon', '--home', home, '--runtime', '0.3.0-rc.2', '--port', String(port), '--token-file', tokenFile,
  ], {}, sb);
  try {
    const token = svc.ready.token;
    const r = await request(port, 'POST', '/reset', { headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' }, body: JSON.stringify({ namespace: 'ns-old' }) });
    assert.equal(r.status, 200, r.body);
    assert.equal(r.json.ok, true);
    assert.equal(existsSync(join(dataDir, 'space-old', 'memory.json')), false);
    assert.equal(existsSync(join(dataDir, 'catalog.json')), false);
    assert.equal(existsSync(dataDir), true);
    assert.deepEqual(readdirSync(dataDir), []);
  } finally { await stopService(svc); rmSync(sb, { recursive: true, force: true }); }
});

test('smoke_client sends the discovered bearer token on every request and fails without one', async () => {
  const token = 'a1b2c3d4e5f60718293a4b5c6d7e8f90';
  const seen = [];
  const srv = http.createServer((req, res) => {
    seen.push({ url: req.url, auth: req.headers.authorization || null });
    if (req.headers.authorization !== 'Bearer ' + token) { res.writeHead(401, { 'Content-Type': 'application/json' }); res.end('{"error":"unauthorized"}'); return; }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    if (req.url === '/health') res.end(JSON.stringify({ ok: true, plugin: 'mock' }));
    else if (req.url === '/retrieve') res.end(JSON.stringify({ chunks: [] }));
    else res.end(JSON.stringify({ ok: true }));
  });
  await new Promise(r => srv.listen(0, '127.0.0.1', r));
  const port = srv.address().port;
  const sb = makeSandbox();
  try {
    mkdirSync(join(sb, 'runs'), { recursive: true });
    writeFileSync(join(sb, 'runs', 'bridge-mock-' + port + '.token'), token + '\n');
    const run = (args, env = {}) => new Promise((resolve) => {
      const child = spawn(process.execPath, [join(sb, 'smoke_client.mjs'), 'http://127.0.0.1:' + port, ...args], { cwd: sb, env: { ...process.env, ...env }, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
      let out = '', err = ''; child.stdout.on('data', d => out += d); child.stderr.on('data', d => err += d);
      child.on('exit', code => resolve({ code, out, err }));
    });
    const ok = await run([]);
    assert.equal(ok.code, 0, ok.err);
    assert.ok(ok.out.includes('HEALTH_BEFORE'));
    assert.ok(seen.length >= 10);
    assert.ok(seen.every(s => s.auth === 'Bearer ' + token), JSON.stringify(seen));
    assert.ok(seen.some(s => s.url === '/health'));
    assert.ok(seen.some(s => s.url === '/reset'));
    // No token anywhere fails loudly without a request.
    const before = seen.length;
    const sb2 = makeSandbox();
    try {
      const missing = await new Promise((resolve) => {
        const child = spawn(process.execPath, [join(sb2, 'smoke_client.mjs'), 'http://127.0.0.1:' + port], { cwd: sb2, env: { ...process.env, MEM_LAB_BRIDGE_TOKEN: '', MEM_LAB_BRIDGE_TOKEN_FILE: '' }, stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
        let out = '', err = ''; child.stdout.on('data', d => out += d); child.stderr.on('data', d => err += d);
        child.on('exit', code => resolve({ code, out, err }));
      });
      assert.notEqual(missing.code, 0);
      assert.match(missing.err, /Missing bridge token/);
      assert.equal(seen.length, before, 'no request should be sent without a token');
    } finally { rmSync(sb2, { recursive: true, force: true }); }
  } finally { srv.close(); rmSync(sb, { recursive: true, force: true }); }
});

test('memos_supervisor applies the same token/origin/content/body guard before proxying', async () => {
  const sb = makeSandbox({ stubBridge: true });
  const port = await freePort();
  const childPort = await freePort();
  const tokenFile = join(sb, 'runs', 'supervisor.token');
  const svc = await spawnService(join(sb, 'memos_supervisor.mjs'), [
    '--port', String(port), '--child-port', String(childPort), '--token-file', tokenFile, '--max-body-bytes', '2048', '--rate-limit', '100',
  ], {}, sb);
  try {
    const token = svc.ready.token;
    assert.equal(token.length, 32);
    assert.equal(readFileSync(tokenFile, 'utf8').trim(), token);
    const body = JSON.stringify({ namespace: 'any' });
    let r = await request(port, 'POST', '/reset', { headers: { 'Content-Type': 'text/plain', Origin: 'https://evil.example' }, body });
    assert.equal(r.status, 401);
    r = await request(port, 'POST', '/reset', { headers: authJson(token, { Origin: 'https://evil.example' }), body });
    assert.equal(r.status, 403);
    r = await request(port, 'POST', '/reset', { headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'text/plain' }, body });
    assert.equal(r.status, 415);
    r = await request(port, 'POST', '/reset', { headers: authJson(token), body: JSON.stringify({ namespace: 'x', pad: 'z'.repeat(4000) }) });
    assert.equal(r.status, 413);
    r = await request(port, 'GET', '/health');
    assert.equal(r.status, 401);
  } finally { await stopService(svc); rmSync(sb, { recursive: true, force: true }); }
});
