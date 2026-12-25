#!/usr/bin/env python3
"""PMem append-only baseline. The template-driven retract demo is opt-in."""
import argparse, hashlib, json, os, re, secrets, shutil, socket, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from lab_auth import ServiceAuth

LAB = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.abspath(os.environ.get('PMEM_SRC') or os.path.join(LAB, 'vendor', 'dsh-PMem', 'src'))
ISOLATED_HOME = os.path.join(LAB, 'homes', 'pilot-pmem')
PMEM_ENV = dict(os.environ)
PMEM_ENV.update({'PYTHONPATH': VENDOR, 'PYTHONUTF8': '1', 'PYTHONIOENCODING': 'utf-8',
                 'USERPROFILE': ISOLATED_HOME, 'HOME': ISOLATED_HOME})

def _run(args, timeout=40):
    p = subprocess.run([sys.executable, '-m', 'pmem.gate.cli'] + args,
                       capture_output=True, timeout=timeout, env=PMEM_ENV, cwd=LAB)
    out = p.stdout.decode('utf-8', errors='replace').strip()
    err = p.stderr.decode('utf-8', errors='replace').strip()
    try:
        data = json.loads(out)
    except Exception:
        raise RuntimeError(f'pmem non-json rc={p.returncode} out={out[-300:]!r} err={err[-300:]!r}')
    if not data.get('ok', True):
        return data
    return data

class BridgeState:
    def __init__(self, root, retract_demo=False):
        self.root = os.path.realpath(root)
        self.retract_demo = retract_demo
        self.lock = threading.Lock()
        os.makedirs(root, exist_ok=True)
    def ns_dir(self, ns):
        h = hashlib.sha256(ns.encode('utf-8')).hexdigest()[:24]
        return os.path.join(self.root, h)
    def db_path(self, ns, subject):
        d = self.ns_dir(ns)
        os.makedirs(d, exist_ok=True)
        sh = hashlib.sha256(subject.encode('utf-8')).hexdigest()[:24]
        db = os.path.join(d, sh + '.db')
        meta = os.path.join(d, sh + '.subject')
        if not os.path.exists(meta):
            with open(meta, 'w', encoding='utf-8') as f:
                f.write(subject)
        if not os.path.exists(db):
            with self.lock:
                if not os.path.exists(db):
                    r = _run(['--db', db, '--json', 'init'])
                    if not r.get('ok', True):
                        raise RuntimeError(f'init failed: {r}')
        return db

FORGET_PATTERNS = [
    re.compile(r'(?:请)?(?:彻底)?忘记关于我的(?P<attr>.+?)的(?:所有|全部)?(?:记录|记忆|信息)'),
    re.compile(r'(?:请)?(?:彻底)?忘记我的(?P<attr>.+?)(?:的)?(?:所有|全部)?(?:记录|记忆|信息)'),
    re.compile(r'forget\s+(?:all\s+)?(?:about\s+)?my\s+(?P<attr>.+)', re.I),
]
UPDATE_PATTERNS = [
    re.compile(r'(?:现在)?最新的?(?P<attr>.+?)(?:已经)?(?:换成|换为|改为|改成|更新为|变成)了?(?P<val>.+)'),
    re.compile(r'我的?(?P<attr>.+?)(?:现在)?(?:已经)?(?:换成|换为|改为|改成|更新为|变成)了?(?P<val>.+)'),
    re.compile(r'(?:the\s+)?(?:latest\s+)?my\s+(?P<attr>.+?)\s+(?:is\s+now|changed\s+to|updated\s+to|became)\s+(?P<val>.+)', re.I),
]

def _clean_attr(s):
    return s.strip().strip('，。,.!?！？：:;； ').strip()

def _parse_update(text):
    for pat in UPDATE_PATTERNS:
        m = pat.search(text)
        if m:
            attr = _clean_attr(m.group('attr'))
            val = _clean_attr(m.group('val'))
            if attr and val:
                return attr, val
    return None

def _parse_forget(text):
    for pat in FORGET_PATTERNS:
        m = pat.search(text)
        if m:
            attr = _clean_attr(m.group('attr'))
            if attr:
                return attr
    return None

def _retract_matching(db, attr):
    """Archive active memories for this subject whose text mentions the updated/forgotten attribute."""
    r = _run(['--db', db, '--json', 'search', attr, '--k', '50', '--mode', 'keyword'])
    if not r.get('ok'):
        raise RuntimeError(f'search before update/forget failed: {r}')
    items = (r.get('data') or {}).get('items') or []
    removed = []
    for it in items:
        txt = it.get('text') or ''
        mid = str(it.get('id') or '')
        if mid and attr in txt:
            rr = _run(['--db', db, '--json', 'retract', mid, '--reason', 'lab-bridge-semantic-update-or-forget'])
            if not rr.get('ok'):
                raise RuntimeError(f'retract failed for {mid}: {rr}')
            removed.append(mid)
    return removed

STATE = None

def _restrict_file(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name == 'nt':
        try:
            user = os.environ.get('USERDOMAIN')
            who = (user + '\\' if user else '') + (os.environ.get('USERNAME') or '')
            if who:
                subprocess.run(['icacls', path, '/inheritance:r', '/grant:r', who + ':F'],
                               capture_output=True, timeout=10)
        except Exception:
            pass


def _write_token_file(path, token):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (token + '\n').encode('utf-8'))
    finally:
        os.close(fd)
    _restrict_file(path)


def provision_token(token_file='', env_token='MEM_LAB_PMEM_TOKEN', env_token_file='MEM_LAB_PMEM_TOKEN_FILE',
                    default_file='', service='pmem-bridge'):
    """Explicit token/env wins, then an existing token file, else a fresh 128-bit token."""
    from_env = os.environ.get(env_token, '')
    path = token_file or os.environ.get(env_token_file, '') or default_file
    if from_env:
        token = from_env.strip()
        if len(token) < 16 or any(c.isspace() for c in token):
            raise ValueError(service + ': token must be at least 16 non-whitespace characters')
        if path:
            _write_token_file(path, token)
        return token, path or None, False
    if path and os.path.exists(path):
        with open(path, encoding='utf-8') as fh:
            token = fh.read().strip()
        if len(token) < 16:
            raise ValueError(service + ': token file is empty or too short: ' + path)
        return token, path, False
    if not path:
        raise ValueError(service + ': no token, token file or default token file available')
    token = secrets.token_hex(16)
    _write_token_file(path, token)
    return token, path, True


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, fmt, *args):
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args)); sys.stderr.flush()
    def _graceful_close_unread(self):
        # RFC 9112 §9.6: half-close write end and drain a bounded prefix (up to
        # 256 KiB within a cumulative 50 ms wall-clock deadline) of any unread
        # request body so Windows Winsock does not emit TCP RST (WinError 10053)
        # on close() before the client reads a 4xx rejection.
        # Note: synchronous uploads >256 KiB without Expect: 100-continue may still reset.
        try:
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        old_timeout = None
        try:
            old_timeout = self.connection.gettimeout()
            deadline = time.monotonic() + 0.05
            remaining = 262144
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.connection.settimeout(left)
                chunk = self.connection.recv(min(4096, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            try:
                self.connection.settimeout(old_timeout)
            except OSError:
                pass
    def _send(self, code, obj, extra_headers=None, drain_unread=False):
        raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        if drain_unread:
            self.send_header('Connection', 'close')
        for key, value in (extra_headers or {}).items():
            if drain_unread and key.lower() == 'connection':
                continue
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        if drain_unread:
            self._graceful_close_unread()
    def _admit(self):
        auth = getattr(STATE, 'auth', None)
        if auth is None:
            self._send(503, {'ok': False, 'error': 'auth_not_configured'}, drain_unread=(self.command == 'POST'))
            return False
        gate = auth.admit(self.headers)
        if gate:
            status, error, headers = gate
            self._send(status, {'ok': False, 'error': error}, headers, drain_unread=(self.command == 'POST'))
            return False
        return True
    def do_GET(self):
        if not self._admit():
            return
        try:
            if '?' in self.path or self.path.rstrip('/') != '/health':
                self._send(404, {'ok': False, 'error': 'unknown endpoint'})
                return
            # Sanitized health: no absolute data path, tool names or store ids.
            self._send(200, {'ok': True, 'mode': 'retract-demo' if STATE.retract_demo else 'append-only'})
        finally:
            STATE.auth.release()
    def do_POST(self):
        if not self._admit():
            return
        try:
            self._handle_post()
        finally:
            STATE.auth.release()
    def _handle_post(self):
        ct = (self.headers.get('Content-Type') or '').strip()
        if not re.match(r'^application/json\s*(?:;|$)', ct, re.I):
            self._send(415, {'ok': False, 'error': 'require_application_json'}, {'Accept': 'application/json'}, drain_unread=True)
            return
        if 'Transfer-Encoding' in self.headers:
            self._send(400, {'ok': False, 'error': 'transfer_encoding_unsupported'}, drain_unread=True)
            return
        cl_values = self.headers.get_all('Content-Length', [])
        if len(cl_values) != 1:
            self._send(400, {'ok': False, 'error': 'invalid_content_length'}, drain_unread=True)
            return
        raw_len = str(cl_values[0]).strip()
        if not raw_len.isascii() or not raw_len.isdigit():
            self._send(400, {'ok': False, 'error': 'invalid_content_length'}, drain_unread=True)
            return
        n = int(raw_len)
        if n > STATE.auth.max_body_bytes:
            self._send(413, {'ok': False, 'error': 'too_large'}, drain_unread=True)
            return
        raw = self.rfile.read(n) if n else b''
        if len(raw) != n:
            self._send(400, {'ok': False, 'error': 'truncated_body'}, drain_unread=False)
            return
        try:
            payload = json.loads(raw.decode('utf-8')) if raw else None
        except Exception:
            self._send(400, {'ok': False, 'error': 'invalid_json'})
            return
        if not isinstance(payload, dict):
            self._send(400, {'ok': False, 'error': 'expected_json_object'})
            return
        if '?' in self.path:
            self._send(404, {'ok': False, 'error': 'unknown endpoint'})
            return
        path = self.path.rstrip('/')
        ns = payload.get('namespace')
        if not isinstance(ns, str) or not ns.strip() or len(ns) > 256:
            self._send(400, {'ok': False, 'error': 'namespace must be a non-empty string'})
            return
        try:
            if path == '/reset':
                d = os.path.realpath(STATE.ns_dir(ns))
                if os.path.dirname(d) != STATE.root or d == STATE.root:
                    raise RuntimeError('namespace outside bridge data directory')
                if os.path.isdir(d):
                    shutil.rmtree(d)
                self._send(200, {'ok': True, 'cleared': True})
                return
            if path == '/maintain':
                self._send(200, {'ok': True})
                return
            if path == '/ingest':
                if payload.get('speaker') != 'user':
                    self._send(200, {'ok': True, 'skipped': 'non-user'})
                    return
                text = str(payload.get('text') or '').strip()
                if not text:
                    self._send(200, {'ok': True, 'skipped': 'empty'}); return
                subject = str(payload.get('subject_id') or 'unknown')
                sid = str(payload.get('session_id') or '')
                db = STATE.db_path(ns, subject)
                forget_attr = _parse_forget(text) if STATE.retract_demo else None
                if forget_attr:
                    try:
                        removed = _retract_matching(db, forget_attr)
                    except Exception as exc:
                        self._send(200, {'ok': False, 'error': str(exc)}); return
                    self._send(200, {'ok': True, 'forget_attr': forget_attr, 'retracted': removed})
                    return
                update = _parse_update(text) if STATE.retract_demo else None
                if update:
                    attr, _val = update
                    try:
                        removed = _retract_matching(db, attr)
                    except Exception as exc:
                        self._send(200, {'ok': False, 'error': str(exc)}); return
                    args = ['--db', db, '--json', 'add', text, '--kind', 'semantic', '--provenance', 'user_explicit']
                    if sid: args += ['--session', sid]
                    r = _run(args)
                    if not r.get('ok'):
                        self._send(200, {'ok': False, 'error': r.get('error') or r}); return
                    self._send(200, {'ok': True, 'update_attr': attr, 'retracted': removed})
                    return
                args = ['--db', db, '--json', 'add', text, '--kind', 'semantic', '--provenance', 'user_explicit']
                if sid: args += ['--session', sid]
                r = _run(args)
                if not r.get('ok'):
                    self._send(200, {'ok': False, 'error': r.get('error') or r}); return
                self._send(200, {'ok': True})
                return
            if path == '/retrieve':
                subject = str(payload.get('subject_id') or 'unknown')
                db = STATE.db_path(ns, subject)
                q = str(payload.get('query') or '').strip()
                if not q:
                    self._send(200, {'ok': True, 'chunks': []}); return
                try:
                    r = _run(['--db', db, '--json', 'search', q, '--k', '8', '--mode', 'keyword'])
                except Exception as exc:
                    self._send(200, {'ok': False, 'error': str(exc)}); return
                if not r.get('ok'):
                    self._send(200, {'ok': False, 'error': r.get('error') or r}); return
                items = (r.get('data') or {}).get('items') or []
                chunks = []
                for it in items:
                    cid = str(it.get('id') or '')
                    txt = it.get('text')
                    if cid and isinstance(txt, str) and txt:
                        chunks.append({'id': cid, 'text': txt, 'subject_id': subject})
                self._send(200, {'ok': True, 'chunks': chunks})
                return
            self._send(404, {'ok': False, 'error': 'unknown endpoint ' + path})
        except Exception as exc:
            self._send(500, {'ok': False, 'error': str(exc)})

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=19128)
    ap.add_argument('--data-dir')
    ap.add_argument('--token-file', help='Bearer token file; generated with owner-only permissions when absent')
    ap.add_argument('--allow-origin', action='append', default=[],
                    help='Additional allowed browser Origin for explicitly configured clients')
    ap.add_argument('--max-body-bytes', type=int, default=2 * 1024 * 1024)
    ap.add_argument('--max-concurrent', type=int, default=4)
    ap.add_argument('--rate-limit', type=int, default=600, help='Authenticated requests per minute')
    ap.add_argument('--retract-demo', action='store_true',
                    help='Enable benchmark-template update/forget rules for API demonstration only')
    a = ap.parse_args()
    global STATE
    if not (1 <= a.port <= 65535):
        ap.error('invalid --port')
    if a.max_body_bytes < 1024 or a.max_concurrent < 1 or a.rate_limit < 1:
        ap.error('invalid limits')
    os.makedirs(ISOLATED_HOME, exist_ok=True)
    mode = 'retract-demo' if a.retract_demo else 'append-only'
    token, token_file, generated = provision_token(
        token_file=a.token_file or '',
        default_file=os.path.join(LAB, 'runs', f'pmem-bridge-{a.port}.token'),
        service='pmem-bridge')
    STATE = BridgeState(a.data_dir or os.path.join(LAB, 'runs', 'pmem-lab-bridge-' + mode), a.retract_demo)
    STATE.auth = ServiceAuth(token, a.port, allowed_origins=a.allow_origin,
                             max_body_bytes=a.max_body_bytes, max_concurrent=a.max_concurrent,
                             rate_limit_per_minute=a.rate_limit)
    srv = BridgeHTTPServer(('127.0.0.1', a.port), Handler)
    # The 128-bit bearer token is printed to stdout and stored in a file only the owner can read.
    sys.stdout.write(json.dumps({'ready': True, 'url': f'http://127.0.0.1:{a.port}', 'mode': mode,
                                 'token': token, 'token_file': token_file, 'token_generated': generated},
                                ensure_ascii=False) + '\n')
    sys.stdout.flush()
    sys.stderr.write(f'PMEM_BRIDGE_READY port={a.port} mode={mode} token_file={token_file}\n'); sys.stderr.flush()
    srv.serve_forever()

if __name__ == '__main__':
    main()
