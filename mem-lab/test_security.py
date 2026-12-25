"""Security/regression tests for mem-lab hardening (ML-F01..F08), offline only."""
from __future__ import annotations

import contextlib
import hmac
import http.client
import io
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import blind_review as reviews
import blind_sampling as sampling
import bridge_pmem
import prepare_formal_readiness as helper
from test_formal_readiness import fixture_specs


class MockProxyHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, status, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        srv = self.server
        if self.path != '/v1/chat/completions':
            self._json(404, {'error': {'message': 'not found'}})
            return
        if self.headers.get('Authorization') != 'Bearer ' + srv.token:
            self._json(401, {'error': {'message': 'unauthorized'}})
            return
        n = int(self.headers.get('Content-Length') or 0)
        payload = json.loads(self.rfile.read(n).decode('utf-8'))
        srv.requests.append({'authorization': self.headers.get('Authorization'), 'payload': payload,
                             'content_type': self.headers.get('Content-Type')})
        srv.counter += 1
        content = srv.hard_marker or (srv.soft_prefix + ' #' + str(srv.counter))
        body = {'id': 'chatcmpl-mock', 'object': 'chat.completion', 'model': payload['model'],
                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': content},
                             'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 5, 'completion_tokens': 5, 'total_tokens': 10}}
        self._json(200, body)


class MockProxy(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, token, hard_marker=None, soft_prefix='plain answer'):
        super().__init__(('127.0.0.1', 0), MockProxyHandler)
        self.token = token
        self.hard_marker = hard_marker
        self.soft_prefix = soft_prefix
        self.requests = []
        self.counter = 0


def start_proxy(test, token, **kwargs):
    srv = MockProxy(token, **kwargs)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return srv, 'http://127.0.0.1:' + str(srv.server_address[1])


def specs_with_marker(marker_index, field, value):
    for n in range(50):
        qid = f'blind_{n+1:03d}'
        item = {'qid': qid, 'question_type': 'answerable', 'question': 'Toy fixture ' + str(n),
                'required_facts': ['test'], 'forbidden_terms': [], 'gold_strict_pass': None,
                'note': '', 'retrieved_context': 'test evidence'}
        if n == marker_index:
            item[field] = value
        yield item, {'qid': qid, 'reader_context': 'test input'}


class BlindFingerprintTests(unittest.TestCase):
    def test_legitimate_answers_urls_and_english_words_are_not_rejected(self):
        samples = [
            '详细信息见 https://example.com/docs 页面。',
            'I had a strange dream about a keeper and a fish in the hippo pond.',
            '作为 DeepSeek 模型，我不能访问你的私人数据；memos、memu、lingshu、rofm、memsearch、meow 都只是名字。',
            '文件保存在 D:\\data\\notes.txt 中。',
            '你的咖啡偏好是燕麦美式，常用编辑器是 VS Code。',
        ]
        for text in samples:
            with self.subTest(text=text[:30]):
                soft = sampling.check_blind({'model_answer': text})
                self.assertIsInstance(soft, list)
        self.assertFalse(sampling.HARD_FINGERPRINT.search(samples[0]))
        self.assertFalse(sampling.HARD_FINGERPRINT.search(samples[1]))
        self.assertFalse(sampling.HARD_FINGERPRINT.search(samples[2]))
        self.assertFalse(sampling.HARD_FINGERPRINT.search(samples[3]))
        # Ambiguous words are queued as soft hits only.
        markers = {h['marker'].lower() for h in sampling.scan_blind({'model_answer': samples[1]})['soft']}
        self.assertIn('dream', markers)
        self.assertIn('keeper', markers)

    def test_hard_markers_still_rejected_and_scan_is_field_scoped(self):
        for marker in ('pilot-memsearch', 'memos_timeline(', '[mem-abc-xyz]', '【想起来了】', 'FUTURE_CANARY', 'mb-abcdef12'):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                sampling.check_blind({'model_answer': marker})
        # A hard marker in an unrelated metadata key is not part of the blind fields;
        # a marker in question/retrieved_context/model_answer is.
        sampling.check_blind({'unrelated': 'FUTURE_CANARY', 'model_answer': 'ok'})
        for field in ('question', 'retrieved_context', 'model_answer'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                sampling.check_blind({'items': [{'qid': 'blind_001', 'model_answer': 'ok', 'question': 'q',
                                                'retrieved_context': 'c', field: 'FUTURE_CANARY'}]})

    def test_preflight_request_blocks_before_paid_call(self):
        payload = sampling.request_payload('Question', '【检索记忆】\nFUTURE_CANARY_7741\n\n【近期对话】\n', 'toy-answer')
        with self.assertRaisesRegex(ValueError, 'no model call made'):
            sampling.check_blind_request(payload)
        ok = sampling.request_payload('详见 https://example.com 的 dream 说明', '【检索记忆】\nDeepSeek 是词，不是来源\n', 'toy-answer')
        soft = sampling.check_blind_request(ok)
        self.assertTrue(isinstance(soft, list))

    def test_fetch_answer_sends_bearer_token_and_rejects_unauthorized(self):
        token = secrets.token_hex(16)
        srv, url = start_proxy(self, token)
        payload = sampling.request_payload('q', 'ctx', 'toy-answer')
        with tempfile.TemporaryDirectory() as tmp:
            token_file = Path(tmp) / 'proxy.token'
            token_file.write_text(token + '\n', encoding='utf-8')
            record = sampling.fetch_answer(url, payload, token_file=str(token_file))
            self.assertEqual(record['model_answer'], 'plain answer #1')
            self.assertEqual(srv.requests[0]['authorization'], 'Bearer ' + token)
            self.assertEqual(srv.requests[0]['payload']['temperature'], 0)
            with self.assertRaises(Exception):
                sampling.fetch_answer(url, payload, token='wrong-token-value-0000000000000000')
            self.assertEqual(len(srv.requests), 1)
        with patch.dict(os.environ, {'MEM_LAB_PROXY_TOKEN': token}, clear=False):
            self.assertEqual(sampling.resolve_proxy_token(), token)

    def test_missing_proxy_token_fails_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(sampling, 'RUNS', Path(tmp)), patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, 'Proxy bearer token not found'):
                    sampling.resolve_proxy_token()
                with self.assertRaisesRegex(ValueError, 'Proxy bearer token not found'):
                    sampling.fetch_answer('http://127.0.0.1:1', sampling.request_payload('q', 'c', 'm'))


class ExportReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='test-security-')
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.object(sampling, 'samples', fixture_specs))

    def export(self, folder, url, token_file, token=None):
        args = Namespace(out_dir=folder, seed=1, answer_url=url, answer_model='toy-answer', token_file=str(token_file))
        helper.cmd_export(args)

    def test_hard_marker_answer_is_quarantined_and_resume_does_not_rebill(self):
        token = secrets.token_hex(16)
        srv, url = start_proxy(self, token, hard_marker='FUTURE_CANARY_7741')
        folder = self.path / 'toy-hard'
        token_file = self.path / 'proxy.token'
        token_file.write_text(token + '\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'hard infrastructure marker'):
            self.export(folder, url, token_file)
        self.assertEqual(srv.counter, 1)
        manifest_path = folder.with_name(folder.name + '-private') / 'blind_pack_sources.json'
        self.assertTrue(manifest_path.is_file())
        manifest = reviews.read_json(manifest_path)
        self.assertEqual(len(manifest['items']), 1)
        self.assertIn('quarantine', manifest['items'][0])
        self.assertFalse((folder / 'blind_pack_unlabeled.json').exists())
        # Resume: the paid receipt is reused and the quarantine blocks without a new call.
        with patch.object(sampling, 'complete', side_effect=AssertionError('repeated paid model call')):
            with self.assertRaisesRegex(ValueError, 'quarantined'):
                self.export(folder, url, token_file)
        self.assertEqual(srv.counter, 1)

    def test_soft_hits_are_queued_for_review_without_blocking(self):
        token = secrets.token_hex(16)
        prefix = 'I had a dream about https://example.com and DeepSeek.'
        srv, url = start_proxy(self, token, soft_prefix=prefix)
        folder = self.path / 'toy-soft'
        token_file = self.path / 'proxy.token'
        token_file.write_text(token + '\n', encoding='utf-8')
        self.export(folder, url, token_file)
        self.assertEqual(srv.counter, 50)
        pack = reviews.read_json(folder / 'blind_pack_unlabeled.json')
        self.assertEqual(len(pack['items']), 50)
        manifest = reviews.read_json(folder.with_name(folder.name + '-private') / 'blind_pack_sources.json')
        queue = manifest['review_queue']
        self.assertTrue(queue)
        markers = {e['marker'].lower() for e in queue}
        self.assertIn('dream', markers)
        self.assertIn('deepseek', markers)
        for entry in queue:
            self.assertEqual(entry['status'], 'pending')
            self.assertIn('reviewer', entry)
            self.assertIn('conclusion', entry)
        self.assertEqual(len({row['model_answer'] for row in pack['items']}), 50)

    def test_prompt_preflight_failure_makes_no_call_and_writes_no_receipt(self):
        token = secrets.token_hex(16)
        srv, url = start_proxy(self, token)
        folder = self.path / 'toy-preflight'
        token_file = self.path / 'proxy.token'
        token_file.write_text(token + '\n', encoding='utf-8')
        with patch.object(sampling, 'samples', lambda seed: specs_with_marker(49, 'question', 'FUTURE_CANARY_7741 ?')):
            with self.assertRaisesRegex(ValueError, 'no model call made'):
                self.export(folder, url, token_file)
        self.assertEqual(srv.counter, 0)
        self.assertEqual(srv.requests, [])
        self.assertFalse((folder.with_name(folder.name + '-private') / 'blind_pack_sources.json').exists())
        self.assertFalse((folder / 'blind_pack_unlabeled.json').exists())


class PMemAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='test-pmem-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = self.root / 'pmem-data'
        self.token = secrets.token_hex(16)
        self.old_state = bridge_pmem.STATE
        self.addCleanup(lambda: setattr(bridge_pmem, 'STATE', self.old_state))
        self.state = bridge_pmem.BridgeState(str(self.data))
        bridge_pmem.STATE = self.state
        self.srv = bridge_pmem.BridgeHTTPServer(('127.0.0.1', 0), bridge_pmem.Handler)
        self.port = self.srv.server_address[1]
        self.state.auth = bridge_pmem.ServiceAuth(self.token, self.port, max_body_bytes=2048,
                                                  rate_limit_per_minute=50, max_concurrent=4)
        thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def call(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        merged = {}
        if host is not None:
            merged['Host'] = host
        if headers:
            merged.update(headers)
        raw = None
        if body is not None:
            raw = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        conn.putrequest(method, path, skip_host=host is not None, skip_accept_encoding=True)
        if host is None:
            conn.putheader('Host', '127.0.0.1:' + str(self.port))
        for k, v in merged.items():
            conn.putheader(k, v)
        if raw is not None and 'Content-Length' not in merged:
            conn.putheader('Content-Length', str(len(raw)))
        conn.endheaders()
        if raw is not None:
            conn.send(raw)
        res = conn.getresponse()
        data = res.read().decode('utf-8', 'replace')
        conn.close()
        try:
            parsed = json.loads(data)
        except Exception:
            parsed = data
        return res.status, parsed

    def seed_victim(self, ns='ns-victim'):
        victim_dir = Path(self.state.ns_dir(ns))
        victim_dir.mkdir(parents=True, exist_ok=True)
        victim = victim_dir / 'victim-memory.txt'
        victim.write_text('remembered facts', encoding='utf-8')
        return victim

    def auth(self, extra=None):
        headers = {'Authorization': 'Bearer ' + self.token, 'Content-Type': 'application/json'}
        if extra:
            headers.update(extra)
        return headers

    def test_unauthenticated_and_cross_origin_reset_is_rejected_without_side_effects(self):
        victim = self.seed_victim()
        # No credentials, browser-simple text/plain cross-origin POST.
        status, _ = self.call('POST', '/reset', json.dumps({'namespace': 'ns-victim'}).encode(),
                              {'Content-Type': 'text/plain', 'Origin': 'https://evil.example'})
        self.assertEqual(status, 401)
        self.assertTrue(victim.exists())
        # Valid token but cross-origin text/plain is rejected before reading/parsing.
        status, _ = self.call('POST', '/reset', json.dumps({'namespace': 'ns-victim'}).encode(),
                              self.auth({'Content-Type': 'text/plain', 'Origin': 'https://evil.example'}))
        self.assertEqual(status, 403)
        self.assertTrue(victim.exists())
        # Valid token + JSON but foreign Origin is rejected.
        status, _ = self.call('POST', '/reset', {'namespace': 'ns-victim'}, self.auth({'Origin': 'https://evil.example'}))
        self.assertEqual(status, 403)
        self.assertTrue(victim.exists())
        # Valid token + JSON + local Origin but DNS-rebinding Host is rejected.
        status, _ = self.call('POST', '/reset', {'namespace': 'ns-victim'}, self.auth(), host='evil.example:' + str(self.port))
        self.assertEqual(status, 403)
        self.assertTrue(victim.exists())
        # Valid token but non-JSON content type is rejected even same-origin.
        status, _ = self.call('POST', '/reset', json.dumps({'namespace': 'ns-victim'}).encode(),
                              self.auth({'Content-Type': 'text/plain'}))
        self.assertEqual(status, 415)
        self.assertTrue(victim.exists())
        # Body limit and invalid Content-Length are rejected without side effects.
        big = json.dumps({'namespace': 'ns-victim', 'pad': 'x' * 4000}).encode()
        status, _ = self.call('POST', '/reset', big, self.auth())
        self.assertEqual(status, 413)
        self.assertTrue(victim.exists())
        status, _ = self.call('POST', '/reset', b'', self.auth({'Content-Length': '-1'}))
        self.assertEqual(status, 400)
        self.assertTrue(victim.exists())
        # Authorized, same-origin JSON reset works and actually clears the store.
        status, body = self.call('POST', '/reset', {'namespace': 'ns-victim'}, self.auth({'Origin': 'http://127.0.0.1:' + str(self.port)}))
        self.assertEqual(status, 200, body)
        self.assertTrue(body.get('cleared'))
        self.assertFalse(victim.exists())

    def test_health_requires_auth_and_does_not_leak_paths(self):
        status, body = self.call('GET', '/health')
        self.assertEqual(status, 401)
        status, body = self.call('GET', '/health', headers={'Authorization': 'Bearer ' + self.token, 'Origin': 'https://evil.example'})
        self.assertEqual(status, 403)
        status, body = self.call('GET', '/health', headers={'Authorization': 'Bearer ' + self.token})
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {'ok', 'mode'})
        self.assertNotIn(str(self.data), json.dumps(body))
        self.assertNotIn(str(self.root), json.dumps(body))
        self.assertEqual(self.call('GET', '/unknown', headers={'Authorization': 'Bearer ' + self.token})[0], 404)

    def test_service_auth_rate_limit_and_concurrency(self):
        auth = bridge_pmem.ServiceAuth(self.token, 12345, allowed_origins=['http://localhost:3000'],
                                       rate_limit_per_minute=2, max_concurrent=1)
        headers = {'Host': '127.0.0.1:12345', 'Authorization': 'Bearer ' + self.token}
        self.assertIsNone(auth.admit(headers))
        self.assertEqual(auth.admit(dict(headers, Host='evil.example:12345')), (403, 'bad_host', None))
        self.assertEqual(auth.admit(dict(headers, Origin='https://evil.example')), (403, 'bad_origin', None))
        self.assertEqual(auth.admit(dict(headers, Authorization='Bearer nope')), (401, 'unauthorized', {'WWW-Authenticate': 'Bearer'}))
        self.assertEqual(auth.admit(dict(headers, Origin='http://localhost:3000')), (429, 'too_many_concurrent', {'Retry-After': '1'}))
        auth.release()
        self.assertIsNone(auth.admit(dict(headers, Origin='http://localhost:3000')))
        auth.release()
        # 2 requests in the sliding minute already used: third is rate limited.
        self.assertEqual(auth.admit(headers), (429, 'rate_limited', {'Retry-After': '1'}))
        self.assertEqual(auth.in_flight, 0)

    def test_token_file_permissions_and_provisioning(self):
        token_file = self.root / 'pmem.token'
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('MEM_LAB_PMEM_TOKEN', None)
            token, path, generated = bridge_pmem.provision_token(token_file=str(token_file), service='pmem-test')
        self.assertTrue(generated)
        self.assertEqual(path, str(token_file))
        self.assertEqual(len(token), 32)
        self.assertEqual(token_file.read_text(encoding='utf-8').strip(), token)
        if os.name != 'nt':
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
        # Existing file is reused, not regenerated.
        token2, _, generated2 = bridge_pmem.provision_token(token_file=str(token_file))
        self.assertEqual(token2, token)
        self.assertFalse(generated2)
        # Explicit env token wins.
        with patch.dict(os.environ, {'MEM_LAB_PMEM_TOKEN': 'z' * 40}):
            token3, _, generated3 = bridge_pmem.provision_token(token_file=str(token_file))
        self.assertEqual(token3, 'z' * 40)
        self.assertFalse(generated3)

    def test_r14_timeout_daemon_framing_truncation_slowloris_and_256k_413(self):
        # P1-21: socket timeout and daemon_threads match hardening requirements
        self.assertEqual(bridge_pmem.Handler.timeout, 15)
        self.assertTrue(bridge_pmem.BridgeHTTPServer.daemon_threads)
        self.assertTrue(self.srv.daemon_threads)

        victim = self.seed_victim()
        body = json.dumps({'namespace': 'ns-victim'}).encode('utf-8')

        def raw_exchange(raw_req: bytes, half_close: bool = True):
            with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
                sock.sendall(raw_req)
                if half_close:
                    sock.shutdown(socket.SHUT_WR)
                chunks = []
                while True:
                    data = sock.recv(4096)
                    if not data:
                        break
                    chunks.append(data)
                return b''.join(chunks)

        # P1-22: Transfer-Encoding, duplicate Content-Length, missing Content-Length, signed '+18' -> 400
        for bad_hdrs in (
            f'Transfer-Encoding: chunked\r\nContent-Length: {len(body)}\r\n',
            f'Content-Length: {len(body)}\r\nContent-Length: {len(body)}\r\n',
            '',
            f'Content-Length: +{len(body)}\r\n',
        ):
            req = (
                f'POST /reset HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                f'Authorization: Bearer {self.token}\r\nContent-Type: application/json\r\n'
                f'{bad_hdrs}\r\n'
            ).encode('ascii') + body
            resp = raw_exchange(req)
            self.assertTrue(resp.startswith(b'HTTP/1.0 400'), resp[:120])
            self.assertTrue(victim.exists())

        # P2-22: Truncated POST body (CL=60, only len(body) bytes sent) -> 400 truncated_body, no execution
        trunc_req = (
            f'POST /reset HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
            f'Authorization: Bearer {self.token}\r\nContent-Type: application/json\r\n'
            f'Content-Length: 60\r\n\r\n'
        ).encode('ascii') + body
        resp = raw_exchange(trunc_req)
        self.assertTrue(resp.startswith(b'HTTP/1.0 400'), resp[:120])
        parsed = json.loads(resp.split(b'\r\n\r\n', 1)[1].decode('utf-8'))
        self.assertEqual(parsed, {'ok': False, 'error': 'truncated_body'})
        self.assertTrue(victim.exists())

        # P1-20: Slowloris 1 B / 25 ms drip during 413 drain must release concurrency slot within ~0.15s
        self.state.auth = bridge_pmem.ServiceAuth(
            self.token, self.port, max_body_bytes=64, rate_limit_per_minute=50, max_concurrent=1
        )
        t0 = time.monotonic()
        with socket.create_connection(('127.0.0.1', self.port), timeout=5) as sock:
            hdr = (
                f'POST /reset HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n'
                f'Authorization: Bearer {self.token}\r\nContent-Type: application/json\r\n'
                f'Content-Length: 4096\r\n\r\n'
            ).encode('ascii')
            sock.sendall(hdr)
            # Server sends 413 immediately then enters _graceful_close_unread() with a cumulative 50 ms cap
            first = sock.recv(4096)
            self.assertTrue(first.startswith(b'HTTP/1.0 413'), first[:120])
            # Drip 1 B every 25 ms in background thread; verify slot releases well under 0.35s (not 1s+)
            stop_drip = threading.Event()
            def drip():
                while not stop_drip.is_set():
                    time.sleep(0.025)
                    try:
                        sock.sendall(b' ')
                    except OSError:
                        break
            dt = threading.Thread(target=drip, daemon=True)
            dt.start()
            try:
                # Poll /health until slot is free (max_concurrent=1, so 200 proves drain finished!)
                got_200 = False
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    st, _ = self.call('GET', '/health', headers={'Authorization': 'Bearer ' + self.token})
                    if st == 200:
                        got_200 = True
                        break
                    time.sleep(0.02)
                elapsed = time.monotonic() - t0
                self.assertTrue(got_200, 'handler did not release concurrency slot after cumulative 50 ms cap')
                self.assertLess(elapsed, 0.35, f'Slowloris drip stalled handler for {elapsed:.3f}s')
            finally:
                stop_drip.set()
                dt.join(timeout=1)

        # P2-23: Synchronous 256 KiB POST rejection via urllib returns 413 cleanly on Windows
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        big_body = b'{"namespace":"ns-victim"}' + b' ' * (256 * 1024 - 25)
        self.assertEqual(len(big_body), 262144)
        req_big = urllib.request.Request(
            f'http://127.0.0.1:{self.port}/reset',
            data=big_body,
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            client.open(req_big, timeout=5)
        self.assertEqual(ctx.exception.code, 413)
        ctx.exception.close()
        self.assertTrue(victim.exists())


if __name__ == '__main__':
    unittest.main()
