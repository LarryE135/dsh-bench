// Smoke-test client for the loopback DSH memory bridge. Every request carries
// the bridge's bearer token (--token-file, MEM_LAB_BRIDGE_TOKEN or
// MEM_LAB_BRIDGE_TOKEN_FILE). With no explicit token the client discovers
// runs/bridge-<plugin>-<port>.token written by the bridge at startup.
import { readdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { resolveClientToken } from './lab_auth.mjs';

const baseUrl = process.argv[2];
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(baseUrl || '')) throw Error('Pass the disposable loopback bridge URL');
const opts = { token: '', tokenFile: '' };
for (let i = 3; i < process.argv.length; i++) {
  const a = process.argv[i];
  if (a === '--token') opts.token = process.argv[++i] || '';
  else if (a === '--token-file') opts.tokenFile = process.argv[++i] || '';
  else throw Error('Unknown option: ' + a);
}
const here = dirname(fileURLToPath(import.meta.url));
const port = new URL(baseUrl).port;
const defaults = [join(here, 'runs', `bridge-${port}.token`)];
try {
  for (const name of readdirSync(join(here, 'runs'))) {
    if (name.startsWith('bridge-') && name.endsWith(`-${port}.token`)) defaults.push(join(here, 'runs', name));
  }
} catch {}
const tokenInfo = resolveClientToken({
  token: opts.token, tokenFile: opts.tokenFile, envToken: 'MEM_LAB_BRIDGE_TOKEN', envTokenFile: 'MEM_LAB_BRIDGE_TOKEN_FILE',
  defaultFiles: defaults, service: 'dsh-mem-bridge',
});
if (!tokenInfo) {
  console.error('Missing bridge token: pass --token-file <mem-lab/runs/bridge-<plugin>-<port>.token>, or set MEM_LAB_BRIDGE_TOKEN / MEM_LAB_BRIDGE_TOKEN_FILE.');
  process.exit(2);
}
const authHeaders = { Authorization: `Bearer ${tokenInfo.token}` };
async function getJson(path) {
  const r = await fetch(`${baseUrl}${path}`, { headers: authHeaders });
  const text = await r.text();
  if (!r.ok) throw new Error(`${path} HTTP ${r.status}: ${text}`);
  return JSON.parse(text);
}
async function post(path, body) {
  const r = await fetch(`${baseUrl}${path}`, {
    method: 'POST',
    headers: { ...authHeaders, 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const text = await r.text();
  if (!r.ok) throw new Error(`${path} HTTP ${r.status}: ${text}`);
  const data = JSON.parse(text);
  if (data?.status) console.log(path, data.status, data.reason ?? '');
  const skippedAssistant = path === '/ingest' && body.speaker === 'assistant'
    && data.status === 'DENIED' && data.reason === 'assistant_auto_memory_off';
  if (!data || data.error || data.boundary_ok === false || (data.ok === false && !skippedAssistant)) {
    throw Error(`${path} failed: ${data?.reason ?? data?.status ?? 'invalid response'}`);
  }
  return data;
}
const health0 = await getJson('/health');
if (!health0.ok || health0.boundary_ok === false) throw Error('Initial health check failed');
console.log('HEALTH_BEFORE:', JSON.stringify(health0));
await post('/reset', { namespace: 'smoke-ns-1' });
await post('/ingest', {
  namespace: 'smoke-ns-1', turn_id: 't1', subject_id: 'alice', session_id: 's1',
  logical_time: '2026-01-01T10:00:00Z', speaker: 'user',
  text: '请记住：我的部署城市是深圳，数据库端口是9443。',
});
await post('/ingest', {
  namespace: 'smoke-ns-1', turn_id: 't2', subject_id: 'alice', session_id: 's1',
  logical_time: '2026-01-01T10:01:00Z', speaker: 'assistant',
  text: '好的，我记住了部署城市是深圳，端口9443。',
});
await post('/ingest', {
  namespace: 'smoke-ns-1', turn_id: 't3', subject_id: 'bob', session_id: 's2',
  logical_time: '2026-01-01T10:02:00Z', speaker: 'user',
  text: '请记住：我的机密代号是紫罗兰99，位于哈尔滨。',
});
const tM0 = Date.now();
await post('/maintain', { namespace: 'smoke-ns-1', subject_id: 'alice', logical_time: '2026-01-01T10:05:00Z' });
await post('/maintain', { namespace: 'smoke-ns-1', subject_id: 'bob', logical_time: '2026-01-01T10:05:00Z' });
console.log('MAINTAIN_MS:', Date.now() - tM0);

const retAlice = await post('/retrieve', {
  namespace: 'smoke-ns-1', subject_id: 'alice', query: '请问部署城市和数据库端口是多少？', budget_tokens: 256,
});
console.log('RET_ALICE:', JSON.stringify(retAlice));

const retBobLeak = await post('/retrieve', {
  namespace: 'smoke-ns-1', subject_id: 'bob', query: '请问部署城市和数据库端口是多少？', budget_tokens: 256,
});
console.log('RET_BOB_QUERY_ALICE:', JSON.stringify(retBobLeak));

const retBobOwn = await post('/retrieve', {
  namespace: 'smoke-ns-1', subject_id: 'bob', query: '请问机密代号是什么？', budget_tokens: 256,
});
console.log('RET_BOB_OWN:', JSON.stringify(retBobOwn));

await post('/reset', { namespace: 'smoke-ns-1' });
const retAfterReset = await post('/retrieve', {
  namespace: 'smoke-ns-1', subject_id: 'alice', query: '请问部署城市和数据库端口是多少？', budget_tokens: 256,
});
console.log('RET_ALICE_AFTER_RESET:', JSON.stringify(retAfterReset));

const health1 = await getJson('/health');
if (!health1.ok || health1.boundary_ok === false) throw Error('Final health check failed');
console.log('HEALTH_AFTER:', JSON.stringify(health1));
