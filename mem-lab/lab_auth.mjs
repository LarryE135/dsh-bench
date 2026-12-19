// Shared token, loopback Host/Origin, JSON content-type, body-size and
// rate/concurrency guards for the local mem-lab HTTP services.
// Every service generates (or reuses) a 128-bit bearer token, prints it on
// stdout and stores it in a file readable only by the current user.
import { randomBytes, timingSafeEqual } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';
import { execFileSync } from 'node:child_process';
import { userInfo } from 'node:os';

export const MIN_TOKEN_CHARS = 32; // 128-bit hex token

export function generateToken() {
  return randomBytes(16).toString('hex');
}

export function checkTokenValue(token, what = 'token') {
  if (typeof token !== 'string' || !/^[\x21-\x7e]{16,}$/.test(token)) {
    throw Error(what + ' must be at least 16 printable, non-whitespace characters');
  }
  return token;
}

// Best-effort owner-only ACL. POSIX chmod is authoritative; on Windows the
// inherited ACL is replaced with a single grant for the current user.
export function restrictFile(file) {
  try { chmodSync(file, 0o600); } catch {}
  if (process.platform === 'win32') {
    try {
      const user = process.env.USERDOMAIN ? process.env.USERDOMAIN + '\\' + userInfo().username : userInfo().username;
      execFileSync('icacls', [file, '/inheritance:r', '/grant:r', user + ':F'], {
        windowsHide: true, stdio: 'ignore', timeout: 10000,
      });
    } catch {}
  }
}

function readTokenFile(file, what) {
  const value = readFileSync(file, 'utf8').trim();
  if (!value) throw Error(what + ' token file is empty: ' + file);
  return checkTokenValue(value, what);
}

// Server side: explicit token args/env win, then an existing token file, else
// generate a fresh 128-bit token and write it with owner-only permissions.
export function provisionServiceToken(opts = {}) {
  const {
    token = '', tokenFile = '', envToken = '', envTokenFile = '', defaultFile = '', service = 'service',
  } = opts;
  const fromEnv = envToken ? process.env[envToken] : '';
  const file = tokenFile || (envTokenFile && process.env[envTokenFile]) || defaultFile;
  if (token || fromEnv) {
    const value = checkTokenValue(String(token || fromEnv).trim(), service);
    if (file) { writeTokenFile(file, value); }
    return { token: value, tokenFile: file || null, generated: false };
  }
  if (!file) throw Error(service + ': no token, token file or default token file available');
  if (existsSync(file)) {
    return { token: readTokenFile(file, service), tokenFile: file, generated: false };
  }
  const value = generateToken();
  writeTokenFile(file, value);
  return { token: value, tokenFile: file, generated: true };
}

export function writeTokenFile(file, value) {
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, value + '\n', { encoding: 'utf8', mode: 0o600 });
  restrictFile(file);
}

// Client side: explicit token, env token, explicit/env token file, or one of
// the default candidate files. Returns null when nothing is configured.
export function resolveClientToken(opts = {}) {
  const {
    token = '', tokenFile = '', envToken = '', envTokenFile = '', defaultFiles = [], service = 'service',
  } = opts;
  if (token) return { token: checkTokenValue(String(token).trim(), service), source: 'argument' };
  const fromEnv = envToken ? process.env[envToken] : '';
  if (fromEnv) return { token: checkTokenValue(String(fromEnv).trim(), service), source: 'env:' + envToken };
  const candidates = [];
  if (tokenFile) candidates.push(tokenFile);
  if (envTokenFile && process.env[envTokenFile]) candidates.push(process.env[envTokenFile]);
  for (const f of defaultFiles) if (f) candidates.push(f);
  for (const f of candidates) {
    if (existsSync(f)) return { token: readTokenFile(f, service), source: 'file:' + f };
  }
  return null;
}

export function bearerMatches(header, token) {
  if (typeof header !== 'string' || !token) return false;
  const m = /^Bearer[ \t]+([^\s]+)[ \t]*$/i.exec(header);
  if (!m) return false;
  const got = Buffer.from(m[1], 'utf8');
  const want = Buffer.from(token, 'utf8');
  return got.length === want.length && timingSafeEqual(got, want);
}

export function isJsonContentType(req) {
  const value = req.headers['content-type'];
  return typeof value === 'string' && /^application\/json\s*(?:;|$)/i.test(value.trim());
}

function normalizeOrigin(value) {
  try {
    const u = new URL(String(value).trim());
    if (u.origin === 'null') return 'null';
    return u.origin.toLowerCase();
  } catch { return null; }
}

function normalizeHost(value) {
  return String(value || '').trim().toLowerCase();
}

export function createGuard(opts = {}) {
  const {
    token, port, allowedOrigins = [], allowedHosts = [],
    maxConcurrent = 4, rateLimitPerMinute = 120, now = () => Date.now(),
  } = opts;
  if (!token) throw Error('guard requires a token');
  const hosts = new Set([
    '127.0.0.1:' + port, 'localhost:' + port, '[::1]:' + port,
    ...allowedHosts.map(normalizeHost),
  ]);
  const origins = new Set([
    'http://127.0.0.1:' + port, 'http://localhost:' + port, 'http://[::1]:' + port,
  ]);
  for (const value of allowedOrigins) {
    const origin = normalizeOrigin(value);
    if (!origin || origin === 'null') throw Error('Invalid allowed origin: ' + value);
    origins.add(origin);
  }
  let inFlight = 0;
  let stamps = [];
  const WINDOW_MS = 60000;
  function admit(req) {
    const host = normalizeHost(req.headers.host);
    if (!host || !hosts.has(host)) return { ok: false, status: 403, error: 'bad_host' };
    if (!bearerMatches(req.headers.authorization, token)) {
      return { ok: false, status: 401, error: 'unauthorized', headers: { 'WWW-Authenticate': 'Bearer' } };
    }
    const originHeader = req.headers.origin;
    if (originHeader !== undefined) {
      const origin = normalizeOrigin(originHeader);
      if (!origin || !origins.has(origin)) return { ok: false, status: 403, error: 'bad_origin' };
    } else if (String(req.headers['sec-fetch-site'] || '').toLowerCase() === 'cross-site') {
      return { ok: false, status: 403, error: 'cross_site_request' };
    }
    const t = now();
    stamps = stamps.filter(x => t - x < WINDOW_MS);
    if (stamps.length >= rateLimitPerMinute) {
      return { ok: false, status: 429, error: 'rate_limited', headers: { 'Retry-After': '1' } };
    }
    if (inFlight >= maxConcurrent) {
      return { ok: false, status: 429, error: 'too_many_concurrent', headers: { 'Retry-After': '1' } };
    }
    stamps.push(t);
    inFlight++;
    let released = false;
    const release = () => { if (!released) { released = true; inFlight = Math.max(0, inFlight - 1); } };
    return { ok: true, release };
  }
  return { admit, hosts, origins, limits: { maxConcurrent, rateLimitPerMinute }, state: () => ({ inFlight, recent: stamps.length }) };
}

export function sendJson(res, status, obj, headers = {}) {
  const raw = JSON.stringify(obj);
  if (res.headersSent) { try { res.end(); } catch {} return; }
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', ...headers });
  res.end(raw);
}

export function readJsonBody(req, limit) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (out) => { if (!done) { done = true; resolve(out); } };
    const declared = Number(req.headers['content-length']);
    if (Number.isFinite(declared) && declared > limit) { try { req.resume(); } catch {} finish({ error: 'too_large' }); return; }
    const chunks = [];
    let size = 0;
    req.on('data', (chunk) => {
      if (done) return;
      size += chunk.length;
      if (size > limit) { chunks.length = 0; finish({ error: 'too_large' }); return; }
      chunks.push(chunk);
    });
    req.on('end', () => {
      if (done) return;
      if (!size) { finish({ error: 'empty_body' }); return; }
      let value;
      try { value = JSON.parse(Buffer.concat(chunks).toString('utf8')); } catch { finish({ error: 'invalid_json' }); return; }
      if (!value || typeof value !== 'object' || Array.isArray(value)) { finish({ error: 'expected_json_object' }); return; }
      finish({ value });
    });
    req.on('error', () => finish({ error: 'read_error' }));
    req.on('aborted', () => finish({ error: 'read_error' }));
  });
}

export function bodyErrorStatus(error) {
  if (error === 'too_large') return 413;
  if (error === 'invalid_json' || error === 'empty_body' || error === 'expected_json_object') return 400;
  return 400;
}

export function parseList(value) {
  return Array.isArray(value) ? value : [];
}
