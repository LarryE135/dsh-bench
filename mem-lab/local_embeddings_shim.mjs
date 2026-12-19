// Local deterministic OpenAI-compatible /v1/embeddings shim for lab experiments.
// Hashed character/word n-gram TF vector, L2-normalised. No external model, no secrets.
// Hardened: loopback Host/Origin checks, JSON content type, exact route and body cap.
// Set EMBED_SHIM_TOKEN (or EMBED_SHIM_TOKEN_FILE) to also require a bearer token;
// it is optional here only because plugins are configured with a non-secret key.
import http from 'node:http';
import { existsSync, readFileSync } from 'node:fs';
import { bearerMatches, isJsonContentType, sendJson } from './lab_auth.mjs';
const port = Number(process.env.EMBED_PORT || 18901);
const DIM = 1024;
const MAX_BODY = 8_000_000;
function configuredToken() {
  if (process.env.EMBED_SHIM_TOKEN) return process.env.EMBED_SHIM_TOKEN.trim();
  const file = process.env.EMBED_SHIM_TOKEN_FILE;
  if (file && existsSync(file)) return readFileSync(file, 'utf8').trim();
  return '';
}
const requiredToken = configuredToken();
function fnv1a(s) { let h = 0x811c9dc5; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193); } return h >>> 0; }
function embed(text, dim = DIM) {
  const s = String(text || '').toLowerCase().replace(/\s+/g, ' ').trim();
  const v = new Float64Array(dim);
  const add = (tok, w) => { if (!tok) return; const h = fnv1a(tok); const idx = h % dim; const sign = ((h >>> 31) & 1) ? -1 : 1; v[idx] += sign * w; };
  const words = s.match(/[a-z0-9_]+/g) || [];
  for (const w of words) { add('w:' + w, 1.0); }
  for (let i = 0; i + 1 < words.length; i++) add('wb:' + words[i] + '_' + words[i + 1], 0.8);
  const cjk = s.replace(/[^\u4e00-\u9fff]/g, '');
  for (let i = 0; i < cjk.length; i++) { add('c:' + cjk[i], 0.6); if (i + 1 < cjk.length) { add('cb:' + cjk.slice(i, i + 2), 1.2); if (i + 2 < cjk.length) add('ct:' + cjk.slice(i, i + 3), 0.7); } }
  let n = 0; for (let i = 0; i < dim; i++) n += v[i] * v[i];
  n = Math.sqrt(n) || 1;
  const out = new Array(dim); for (let i = 0; i < dim; i++) out[i] = v[i] / n;
  return out;
}
const server = http.createServer((req, res) => {
  const target = String(req.url || '');
  const host = String(req.headers.host || '').trim().toLowerCase();
  const allowedHosts = new Set(['127.0.0.1:' + port, 'localhost:' + port]);
  if (!allowedHosts.has(host)) return sendJson(res, 403, { error: { message: 'bad_host' } });
  const origin = req.headers.origin;
  if (origin !== undefined) {
    const allowed = new Set(['http://127.0.0.1:' + port, 'http://localhost:' + port]);
    if (!allowed.has(String(origin).trim().toLowerCase())) return sendJson(res, 403, { error: { message: 'bad_origin' } });
  }
  if (requiredToken && !bearerMatches(req.headers.authorization, requiredToken)) {
    return sendJson(res, 401, { error: { message: 'unauthorized' } }, { 'WWW-Authenticate': 'Bearer' });
  }
  if (req.method === 'GET' && (target === '/health' || target === '/v1/models')) {
    return sendJson(res, 200, { ok: true, object: 'list', data: [{ id: 'local-hash-1024', object: 'model' }] });
  }
  if (target !== '/v1/embeddings') { req.resume(); return sendJson(res, 404, { error: { message: 'not found' } }); }
  if (req.method !== 'POST') return sendJson(res, 405, { error: { message: 'method_not_allowed' } }, { Allow: 'POST' });
  if (!isJsonContentType(req)) { req.resume(); return sendJson(res, 415, { error: { message: 'require_application_json' } }); }
  const chunks = []; let size = 0; let tooLarge = false;
  req.on('data', c => {
    if (tooLarge) return;
    size += c.length;
    if (size > MAX_BODY) { tooLarge = true; chunks.length = 0; } else chunks.push(c);
  });
  req.on('end', () => {
    if (tooLarge) { sendJson(res, 413, { error: { message: 'too_large' } }); return; }
    let body;
    try {
      body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (!body || typeof body !== 'object' || Array.isArray(body)) throw Error('expected object');
    } catch (err) { sendJson(res, 400, { error: { message: String(err?.message || err) } }); return; }
    const inputs = Array.isArray(body.input) ? body.input : [body.input ?? ''];
    const dim = Math.max(1, Math.min(4096, Number(body.dimensions) || DIM));
    const data = inputs.map((t, index) => ({ object: 'embedding', index, embedding: embed(t, dim) }));
    const tokens = inputs.reduce((a, t) => a + String(t).length, 0);
    sendJson(res, 200, { object: 'list', model: String(body.model || 'local-hash-1024'), data, usage: { prompt_tokens: tokens, total_tokens: tokens } });
  });
});
server.listen(port, '127.0.0.1', () => { console.error('[embeddings-shim] ready http://127.0.0.1:' + port + '/v1'); });
