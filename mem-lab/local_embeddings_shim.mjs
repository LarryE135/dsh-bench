// Local deterministic OpenAI-compatible /v1/embeddings shim for lab experiments.
// Hashed character/word n-gram TF vector, L2-normalised. No external model, no secrets.
import http from 'node:http';
const port = Number(process.env.EMBED_PORT || 18901);
const DIM = 1024;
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
  const send = (code, obj) => { res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8' }); res.end(JSON.stringify(obj)); };
  if (req.method === 'GET' && (req.url === '/health' || req.url === '/v1/models')) return send(200, { ok: true, object: 'list', data: [{ id: 'local-hash-1024', object: 'model' }] });
  if (req.method !== 'POST' || !req.url.startsWith('/v1/embeddings')) return send(404, { error: { message: 'not found' } });
  const chunks = []; let size = 0;
  req.on('data', c => { size += c.length; if (size <= 8_000_000) chunks.push(c); });
  req.on('end', () => {
    try {
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      const inputs = Array.isArray(body.input) ? body.input : [body.input ?? ''];
      const dim = Math.max(1, Math.min(4096, Number(body.dimensions) || DIM));
      const data = inputs.map((t, index) => ({ object: 'embedding', index, embedding: embed(t, dim) }));
      const tokens = inputs.reduce((a, t) => a + String(t).length, 0);
      send(200, { object: 'list', model: String(body.model || 'local-hash-1024'), data, usage: { prompt_tokens: tokens, total_tokens: tokens } });
    } catch (err) { send(400, { error: { message: String(err?.message || err) } }); }
  });
});
server.listen(port, '127.0.0.1', () => { console.error('[embeddings-shim] ready http://127.0.0.1:' + port + '/v1'); });
