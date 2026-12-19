"""Offline DSH / Lingshu 0.12.0 replay. Each Adapter and reset owns a fresh epoch.
No benchmark imports or answer-dependent rules. Reads preserve native order and ownership.
"""
from __future__ import annotations
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from queue import Queue, Empty
import re
import shutil
import subprocess
import sys
import threading
import time
from uuid import uuid4

BASE = Path(__file__).resolve().parent
HOMES = BASE.parent / 'homes'
LOCAL = Path(os.environ.get('LOCALAPPDATA', '.'))
NODE = Path(os.environ.get('DSH_T3_NODE', LOCAL / 'dsh-nodes/node-v24.24.0-win-x64/node.exe')).resolve()
RUNTIME = Path(os.environ.get('DSH_T3_RUNTIME', LOCAL / 'dsh-rc030-2')).resolve()
TOKEN = re.compile(r'[\u4e00-\u9fff]|[a-zA-Z0-9_]+|[^\s]')
MODES = ('isolated', 'shared', 'private', 'shared_private')
TIMEOUT = 120


def _digest(s):
    return sha256(s.encode('utf-8')).hexdigest()


def _json(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _utc():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class _Failure(Exception):
    pass


def _require(valid, code):
    if not valid:
        raise _Failure(code)


def _id(value):
    _require(isinstance(value, str) and value.strip(), 'invalid_identifier')
    value.encode('utf-8')
    return value


def _logical(value):
    _require(isinstance(value, str) or type(value) is int or
             (type(value) is float and math.isfinite(value)), 'invalid_logical_time')
    if isinstance(value, str):
        value.encode('utf-8')
    return value


def _environment(home):
    # Deliberately exclude inherited DSH/MDCG/LLM settings, proxy config and credentials.
    env = {k: os.environ[k] for k in ('SYSTEMROOT','COMSPEC','WINDIR','PATHEXT','SYSTEMDRIVE',
                                     'PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS') if k in os.environ}
    system = Path(env['SYSTEMROOT'])
    env.update(PATH=os.pathsep.join(map(str, [NODE.parent, Path(sys.executable).parent,
                                              system/'System32', system])),
               HOME=str(home), USERPROFILE=str(home), DSH_HOME=str(home),
               HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):],
               APPDATA=str(home/'app'), LOCALAPPDATA=str(home/'local'),
               TEMP=str(home/'tmp'), TMP=str(home/'tmp'), MDCG_AUX_ROOT=str(home/'mdcg-aux'),
               MDCG_WRITELIMIT='1', DSH_TELEMETRY_DISABLED='1', DSH_PERMISSION_MODE='read-only',
               PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1')
    return env


def profile_for(root):
    """Only load an installed disposable lab profile. Never import existing memory or settings."""
    root = Path(root).absolute()
    if root.parent != HOMES or root.resolve(strict=True) != root:
        raise ValueError('Expected a dedicated lab home under mem-lab/homes')
    profile = root / 'profiles/web'
    for entry in (profile / 'package.json', profile / 'node_modules/@furongjun1999/dsh-memory'):
        if not entry.resolve(strict=True).is_relative_to(profile):
            raise ValueError('Package outside the dedicated lab profile')
    return profile


def _init_home(home):
    import _winapi
    profile = profile_for(home.parents[1])
    _require(home.resolve() == home, 'unsafe_home')
    home.mkdir(exist_ok=False)
    # In 0.12.0 the hook tries to acquire a lock before creating its parent.
    # Pre-create logs so each user turn doesn't spin 3 x 800 ms and lose audit entries.
    for d in ('logs','work','tmp','app','local','sessions','mdcg-aux','profiles/web'):
        (home / d).mkdir(parents=True)
    web = home / 'profiles/web'
    shutil.copyfile(profile/'package.json', web/'package.json')
    _winapi.CreateJunction(str(profile/'node_modules'), str(web/'node_modules'))


class _Worker:
    """One sequential pipe, one real host and MCP child. No automatic write retries."""
    def __init__(self, home, private, *, resume=False):
        if not resume:
            _init_home(home)
        self.home = home
        self.private = private
        self.mail = Queue()
        self.last = 'c2-' + uuid4().hex
        self.proc = subprocess.Popen(
            [NODE, BASE/'host.mjs', RUNTIME, 'private' if private else 'default'],
            cwd=home, env=_environment(home), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        self.reader = threading.Thread(target=self._reader, daemon=True)
        self.reader.start()
        try:
            hello = self._receive()
            _require(hello.get('ready') and 'cg' in hello['globalTools'], 'startup_failed')
            self.global_tools = hello['globalTools']
        except BaseException:
            self.stop()
            raise

    def _reader(self):
        try:
            for line in self.proc.stdout:
                if line.startswith(b'C2 '):
                    self.mail.put(json.loads(line[3:]))
        finally:
            self.mail.put(None)

    def _receive(self):
        try:
            row = self.mail.get(timeout=TIMEOUT)
        except Empty:
            self.stop()
            raise _Failure('host_timeout') from None
        _require(isinstance(row,dict), 'host_unavailable')
        if not row.get('ok'):
            raise _Failure(row.get('reason','host_error'))
        return row

    def call(self, op, sid=None, **payload):
        _require(self.proc.poll() is None, 'host_stopped')
        nonce = uuid4().hex
        self.proc.stdin.write((_json(dict(id=nonce, op=op, sid=sid or self.last, **payload))+'\n').encode())
        self.proc.stdin.flush()
        out = self._receive()
        _require(out.pop('id',None)==nonce, 'reply_mismatch')
        self.last = sid or self.last
        return out

    def stop(self):
        p = self.proc
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=12)
        except subprocess.TimeoutExpired:
            if p.poll() is None:
                subprocess.run([str(Path(os.environ['SYSTEMROOT'])/'System32/taskkill.exe'),
                                '/PID',str(p.pid),'/T','/F'], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=12)
                p.wait(timeout=10)
        self.reader.join(timeout=2)
        p.stdout.close()
        return p.returncode


def _pack(raw, budget):
    packed, used, total = [], 0, 0
    for chunk in raw:
        body = chunk['text'].strip()
        tokens = list(TOKEN.finditer(body))
        total += len(tokens)
        take = min(len(tokens),budget-used)
        if take:
            cut = body if take==len(tokens) else body[:tokens[take-1].end()]
            packed.append(dict(chunk,text=cut))
            used += take
    return dict(raw_chunks=raw, chunks=packed, budget_tokens=budget, raw_tokens=total,
                used_tokens=used, truncated=total>used, tokenizer='mem-bench-char-word-v2')


class Adapter:
    """Windows Python entry. No implicit sleeps. Shared modes are diagnostic only."""
    def __init__(self, root: Path, *, mode='isolated'):
        if mode not in MODES:
            raise ValueError('Unknown mode')
        self.mode = mode
        self.shared = mode in ('shared','shared_private')
        self.private = mode in ('private','shared_private')
        if sys.platform != 'win32' or not NODE.is_file() or not RUNTIME.is_dir():
            raise RuntimeError('Requires Windows with DSH_T3_NODE and DSH_T3_RUNTIME configured')
        self.root = Path(root).absolute()
        profile_for(self.root)
        self._lock = threading.RLock()
        self.closed = False
        self.workers = {}
        self._fresh()

    def _fresh(self):
        self.epoch = uuid4().hex[:16]
        self.path = self.root / ('e'+self.epoch)
        _require(self.path.resolve().parent == self.root,'unsafe_root')
        self.path.mkdir(exist_ok=False,parents=True)
        self.path = self.path.resolve()
        self.sessions = {}
        self.written = {}
        self.current = {}
        self.counters = Counter()
        self.statuses = Counter()
        self.last_ingest = {}
        self.generation = 0
        self.seq = 0

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        if not self.close()['ok'] and exc[0] is None:
            raise RuntimeError('Unclean DSH shutdown')

    def _stop_all(self):
        codes = []
        for w in self.workers.values():
            codes.append(w.stop())
        self.workers.clear()
        _require(all(code==0 for code in codes),'unclean_shutdown')
        return len(codes)

    def close(self):
        with self._lock:
            if self.closed:
                return {'ok':True,'closed':True}
            try:
                return self._execute('close',lambda:dict(closed=True,stopped=self._stop_all()))
            finally:
                self.closed = True

    def reset(self):
        with self._lock:
            def do():
                count = self._stop_all()
                self._fresh()
                return dict(stopped=count, fresh=True, root=str(self.path), mode=self.mode)
            return self._execute('reset',do)

    def restart(self):
        """Diagnostic restart of the same stores. No reset or replay."""
        def do():
            saved = [(key,w.home) for key,w in self.workers.items()]
            self._stop_all()
            self.generation += 1
            self.current.clear()
            for key,home in saved:
                self.workers[key] = _Worker(home,self.private,resume=True)
            return dict(restarted=len(saved))
        return self._execute('restart',do)

    def _worker(self, subject):
        key = '*' if self.shared else subject
        if key not in self.workers:
            if None in self.workers:
                self.workers[key] = self.workers.pop(None)
            else:
                self.workers[key] = _Worker(self.path/('h'+uuid4().hex[:12]),self.private)
        return self.workers[key]

    def _session(self, subject, source):
        if source is None and subject in self.current:
            return self.current[subject]
        if source is not None:
            _id(source)
        key = _json([self.epoch,self.generation,subject,source])
        sid = 'c2-'+_digest(key)[:32]
        _require(self.sessions.setdefault(sid,subject)==subject, 'session_collision')
        return sid

    def _execute(self, op, run):
        with self._lock:
            if self.closed:
                return dict(ok=False,status='ERROR',reason='adapter_closed',**({'chunks':[]}
                            if op=='retrieve' else {}))
            start = time.perf_counter()
            when = _utc()
            try:
                out = run()
            except Exception as e:
                out = dict(status='ERROR',reason=str(e) if isinstance(e,_Failure) else 'adapter_exception')
                if op=='retrieve':
                    out.update(chunks=[],raw_chunks=[])
            self.seq += 1
            self.counters[op] += 1
            out.setdefault('status','OK')
            if out['status']=='ERROR':
                self.counters['errors'] += 1
            if op=='ingest':
                self.statuses[out['status']] += 1
            out.setdefault('ok',out['status']!='ERROR')
            out.update(op=op,epoch=self.epoch,sequence=self.seq,wall_started_at=when,wall_finished_at=_utc(),
                       elapsed_ms=round((time.perf_counter()-start)*1000,3))
            try:
                with (self.path/'events.jsonl').open('a',encoding='utf8',newline='\n') as f:
                    f.write(_json(out)+'\n')
            except (OSError,ValueError,UnicodeError):
                out.update(ok=False,status='ERROR',reason='audit_write_failed')
                self.counters['errors'] += 1
            return out

    def ingest(self, turn: dict):
        def do():
            _require(isinstance(turn,dict), 'invalid_turn')
            subject = _id(turn.get('subject_id'))
            source = _id(turn.get('session_id'))
            turn_hash = _digest(_id(turn.get('turn_id')))
            role = turn.get('speaker')
            _require(isinstance(role,str) and role.lower() in ('user','assistant'), 'invalid_speaker')
            text = turn.get('text')
            _require(isinstance(text,str) and text.strip(), 'invalid_text')
            text.encode('utf8')
            logical = _logical(turn.get('logical_time'))
            sid = self._session(subject,source)
            w = self._worker(subject)
            wall = time.perf_counter()
            prior = self.last_ingest.get(subject)
            self.last_ingest[subject] = wall
            # Only these three fields cross the RPC boundary, with a random call nonce.
            out = w.call('ingest',sid,role=role.lower(),text=text)
            _require(out.get('recent_ok') is True and out.get('warmup_ok') is True, 'hook_failure')
            self.current[subject] = sid
            _require(out.get('status') in ('ACCEPT','DUPLICATE','DEFER','DENIED','ERROR') and
                     out.get('reason'), 'invalid_status')
            key = (w.home.name, out.get('node_id'))
            source = (subject, _digest(text.strip()))
            if out['status'] == 'ACCEPT':
                self.written[key] = source
            elif out['status'] == 'DUPLICATE' and out['reason'] in ('exact_dup', 'deduped'):
                _require(self.written.get(key) == source, 'duplicate_source_mismatch')
            out.update(ok=out['status'] in ('ACCEPT','DUPLICATE'), written=out['status']=='ACCEPT',
                       session=sid, store=w.home.name, logical_time=logical, turn_hash=turn_hash,
                       subject_hash=_digest(subject), wall_interval_ms=None if prior is None else round((wall-prior)*1000,3))
            return out
        return self._execute('ingest',do)

    def maintain(self, subject_id, logical_time, *, session_id=None):
        def do():
            subject = _id(subject_id)
            sid = self._session(subject,session_id)
            logical = _logical(logical_time)
            w = self._worker(subject)
            return dict(w.call('maintain',sid),session=sid,store=w.home.name,
                        logical_time=logical_time,action='cg_info_barrier')
        return self._execute('maintain',do)

    def retrieve(self, subject_id, query, budget_tokens=256, *, session_id=None):
        def do():
            subject = _id(subject_id)
            _require(isinstance(query,str) and query.strip(), 'invalid_query')
            _require(type(budget_tokens) is int and budget_tokens>=0, 'invalid_budget')
            query_hash = _digest(query)
            sid = self._session(subject,session_id)
            w = self._worker(subject)
            native = w.call('retrieve',sid,query=query)
            raw = []
            for row in native['rows']:
                owner = self.sessions.get(row['sid'])
                raw.append(dict(text=row['text'],subject_id=owner,chunk_id=row['chunk_id']))
            result = _pack(raw,budget_tokens)
            bad = sum(chunk['subject_id']!=subject for chunk in raw)
            self.counters['boundary_findings'] += bad
            self.counters['rawOverBudgetCount'] += int(result['truncated'])
            return dict(**result,freshness=native['freshness'],session=sid,store=w.home.name,
                        query_hash=query_hash,boundary_ok=not bad,foreign_or_unknown=bad)
        return self._execute('retrieve',do)

    def health(self):
        def do():
            if not self.workers:
                self._worker(None)
            rows = [dict(w.call('health'),store=w.home.name,pid=w.proc.pid) for w in self.workers.values()]
            _require(all(r['write_limit'] and not r['stub_calls'] and r['private_config']==self.private and
                         r['observed_private']==(r['observed_record_calls'] if self.private else 0)
                         for r in rows),'invalid_host_state')
            return dict(plugin='lingshu',version='0.12.0',runtime='0.3.0-rc.2',root=str(self.path),
                        ok=not self.counters['errors'], mode=self.mode,subject_isolation=not self.shared,
                        memory_session_private=self.private,write_limit=True,liveLlm=False,
                        globalTools=sorted(set().union(*(r['globalTools'] for r in rows))),
                        llmStats={'calls':sum(r['stub_calls'] for r in rows)},instances=rows,
                        node_count=sum(r['node_count'] for r in rows),bridgeStats=dict(self.counters),
                        boundary_ok=not self.counters['boundary_findings'],statuses=dict(self.statuses))
        return self._execute('health',do)
