#!/usr/bin/env python3
"""记账代理：夹在 DSH 和 api.deepseek.com 之间，原样转发请求，顺手把每次调用的 usage 记下来。

为什么要它：不同插件/DSH 版本记日志的方式不一样，但 DeepSeek API 每次回包里的 usage 字段是统一的
（prompt_cache_hit_tokens 缓存命中、prompt_cache_miss_tokens 未命中、completion_tokens 输出）。
在网络这一层记账，四个对照臂用的是同一把尺子。

用法：python usage_proxy.py --port 8701 --log runs/usage_std.jsonl   （一般不用手动开：bench.py 会自动起停）
DSH 的 DeepSeek 适配器走 Anthropic Messages 协议，默认地址 https://api.deepseek.com/anthropic；
公共覆盖层 overlays/common.patch.yml 把它改成 http://127.0.0.1:<端口>/anthropic，请求就先经过这里。
runner 每跑一道题前会 POST /__tag 设置“当前题号”，日志里每行都带这个标签。
每份作答另有一次性 URL 前缀，切换标签后旧前缀失效，前缀不转发给上游。
"""
import argparse, base64, hmac, http.client, json, os, secrets, ssl, sys, threading, time
import hashlib
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit, urlunsplit

import integrity
import isolation

MAX_USAGE_BODY = 8_000_000


def attempt_headers(headers, route=None):
    """仅展开显式请求的 Go 会话头。探针独立，作答内复用，路由前缀留在本机。"""
    result = isolation.checked_headers(headers)
    for key, value in result.items():
        if key.lower() == "x-opencode-session" and value == "{attempt}":
            session = hashlib.sha256(route.encode()).hexdigest()[:32] if route else secrets.token_hex(16)
            result[key] = "dsh-" + session
    return result


def _token_count(value):
    # 原样字段只记合法计数。显式坏值用 null 占位，让计价端区分缺省与异常。
    return value if type(value) is int and value >= 0 else None


def extract_usage(obj, acc):
    """从一个 JSON 对象里找 usage（OpenAI 兼容格式 + Anthropic 格式都认），以及工具调用数。
    Anthropic 流式：message_start 事件的 usage 在 obj["message"]["usage"]（输入 token），
    message_delta 事件的 usage 在顶层（输出 token）。两处都要读。"""
    if isinstance(obj, dict) and isinstance(obj.get("message"), dict):
        if isinstance(obj["message"].get("model"), str):
            acc["resp_model"] = obj["message"]["model"]  # 服务端实际使用的模型名，用来核对版本
        if isinstance(obj["message"].get("usage"), dict):
            extract_usage({"usage": obj["message"]["usage"]}, acc)
    if isinstance(obj, dict) and isinstance(obj.get("model"), str) and ("choices" in obj or obj.get("type") == "message"):
        acc["resp_model"] = obj["model"]
    u = obj.get("usage") if isinstance(obj, dict) else None
    if isinstance(u, dict):
        for k in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
                  "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
            if k in u:
                acc[k] = _token_count(u[k])  # 流式时最后一块才带完整 usage，取最后值
        creation = u.get("cache_creation")
        if isinstance(creation, dict):
            for k in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"):
                if k in creation:
                    acc.setdefault("cache_creation", {})[k] = _token_count(creation[k])
        elif creation is not None:
            acc["usage_decode_error"] = "invalid cache_creation"
        st = u.get("server_tool_use") or {}
        if isinstance(st, dict) and type(st.get("web_search_requests")) is int:
            acc["web_search_requests"] = st["web_search_requests"]  # 服务端联网搜索次数（可能按次计费）
        pd = u.get("prompt_tokens_details")
        if isinstance(pd, dict):
            if "cached_tokens" in pd:
                acc["prompt_cache_hit_tokens"] = _token_count(pd["cached_tokens"])
        elif pd is not None:
            acc["usage_decode_error"] = "invalid prompt_tokens_details"
        d = u.get("completion_tokens_details") or {}
        if isinstance(d, dict) and type(d.get("reasoning_tokens")) is int:
            acc["reasoning_tokens"] = d["reasoning_tokens"]
    choices = (obj.get("choices") or []) if isinstance(obj, dict) else []
    for ch in choices:
        if len(choices) > 1 or ch.get("index", 0) != 0:
            acc["multiple_choices"] = True
        tc = (ch.get("delta") or ch.get("message") or {}).get("tool_calls") or []
        for pos, t in enumerate(tc):
            # SSE 参数分片共用同一 index。非流式消息有时只给 id。
            acc.setdefault("_tool_idx", set()).add(t.get("index", t.get("id", pos)))
    if isinstance(obj, dict) and obj.get("type") == "content_block_start" and (obj.get("content_block") or {}).get("type") == "tool_use":
        acc.setdefault("_tool_idx", set()).add(obj.get("index"))
    if isinstance(obj, dict) and obj.get("type") == "message":
        for pos, block in enumerate(obj.get("content") or []):
            if isinstance(block, dict) and block.get("type") == "tool_use":
                acc.setdefault("_tool_idx", set()).add(pos)


def derived_fields(acc):
    """审计 R-21（下游#9）：OpenAI 口径的网关只回 prompt_tokens 与 cached_tokens，不回 prompt_cache_miss_tokens，
    外部脚本按日志求和会把 miss 当 0（下游实测费用低估约 40%）。这里补一个推导值，单独放在 derived 里，
    不和上游原值混在一起（analyze 区分“显式 0”和“缺失”）。"""
    pt, hit = acc.get("prompt_tokens"), acc.get("prompt_cache_hit_tokens")
    if (type(pt) is int and type(hit) is int and "prompt_cache_miss_tokens" not in acc and 0 <= hit <= pt):
        return {"prompt_cache_miss_tokens": pt - hit, "method": "prompt_tokens - prompt_cache_hit_tokens",
                "note": "推导值，不是上游返回的原值"}
    return None


def check_log_writable(path):
    """审计 RT-07：启动前预打开用量日志（不写内容），不可写立即拒绝启动（在付费请求之前暴露问题）。"""
    if not path:
        raise OSError("用量日志路径为空")
    p = os.path.abspath(path)
    d = os.path.dirname(p) or "."
    if not os.path.isdir(d):
        raise OSError(f"用量日志目录不存在：{d}")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.fstat(fd)
    finally:
        os.close(fd)
    return p


def load_secrets(path):
    """读取只读挂载的代理 secret 文件（headers + upstream userinfo）；失败抛 ValueError/OSError。"""
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if not isinstance(doc, dict):
        raise ValueError("secret 文件必须是 JSON 对象")
    headers = doc.get("headers") or {}
    if not isinstance(headers, dict):
        raise ValueError("secret.headers 必须是对象")
    auth = doc.get("upstream_auth")
    if auth is not None:
        if not isinstance(auth, dict):
            raise ValueError("secret.upstream_auth 必须是对象")
        auth = {"username": str(auth.get("username") or ""), "password": str(auth.get("password") or "")}
    return {"headers": {str(k): str(v) for k, v in headers.items()}, "upstream_auth": auth}


def split_upstream(upstream, auth=None):
    """把 upstream URL 里的 userinfo 剥出来单独保存（不进日志/命令行/Host 头）。"""
    raw = str(upstream)
    url = urlsplit(raw)
    if url.username is None and url.password is None:
        return raw, auth
    if auth is None:
        auth = {"username": unquote(url.username or ""), "password": unquote(url.password or "")}
    host = url.hostname or ""
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    safe = urlunsplit((url.scheme, host + (f":{url.port}" if url.port else ""), url.path, url.query, url.fragment))
    return safe, auth


def _init_server(srv, log, error_marker=None):
    srv.log = log; srv.tag = None; srv.upstream_auth = None
    srv.dropped = 0; srv.tag_rejected = 0
    srv.binding = None
    srv.draining = False
    srv.active = 0
    srv.idle = threading.Condition()
    # _fatal_pending 立即阻断新请求；fatal 在错误标记落盘后才对外可见，
    # 避免观察者（测试/外层 runner）看到 fatal=True 却读到空标记的竞态。
    srv.log_errors = 0; srv.fatal = False; srv._fatal_pending = False; srv.unwritten_records = []
    srv.log_error = 0
    srv.last_log_error = None; srv.error_marker = error_marker; srv._log_error_printed = False


def decoded_chunks(chunks, encoding):
    """Decode for accounting only, with bounded output from each gzip step."""
    if encoding in ("", "identity"):
        yield from chunks
        return
    if encoding not in ("gzip", "x-gzip"):
        raise ValueError("unsupported content encoding")
    decoder = None
    for chunk in chunks:
        while chunk:
            if decoder is None or decoder.eof:
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            yield decoder.decompress(chunk, max_length=65536)
            chunk = decoder.unused_data if decoder.eof else decoder.unconsumed_tail
    if decoder is None or not decoder.eof:
        raise ValueError("incomplete gzip response")


def _response_lines(chunks):
    """Accept CR, LF and CRLF, including a CRLF split across reads or gzip blocks."""
    tail = bytearray()
    after_cr = False
    for chunk in chunks:
        if not chunk:
            continue
        if after_cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        after_cr = chunk.endswith(b"\r")
        for index, part in enumerate(chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")):
            if index:
                yield bytes(tail)
                tail.clear()
            tail.extend(part[:MAX_USAGE_BODY + 1 - len(tail)])
    if tail:
        yield bytes(tail)


def _usage_payloads(chunks, acc):
    """Yield (event, data) once per SSE event, or (None, body) for plain JSON."""
    payload = bytearray()
    event = None
    oversized = False
    for line in _response_lines(chunks):
        if event is None and not payload and not oversized:
            line = line.removeprefix(b"\xef\xbb\xbf").lstrip()
            if not line:
                continue
            if not line.startswith((b"{", b"[")):
                event = b""
        if event is not None and not line:
            if payload and not oversized:
                yield event, payload
            payload = bytearray()
            event = b""
            oversized = False
            continue
        if oversized:
            continue
        if len(line) > MAX_USAGE_BODY:
            acc["usage_decode_error"] = "response line too large"
            oversized = True
            continue
        if event is not None:
            field, _, value = line.partition(b":")
            if field == b"event":
                event = value.strip()
                if event == b"error":
                    acc["stream_error"] = True
                continue
            if field != b"data":  # comments, id, retry, extension fields
                continue
            line = value.removeprefix(b" ")
        if len(payload) + len(line) > MAX_USAGE_BODY:
            acc["usage_decode_error"] = "response payload too large"
            oversized = True
            continue
        payload.extend(line)
        payload.extend(b"\n")
    if payload and not oversized:
        yield event, payload


def response_usage(chunks, encoding, acc=None):
    """解析仅用于记账，原始响应仍逐块转发。连接中断前提取的用量留在调用方的 acc 里。"""
    if acc is None:
        acc = {}
    chunks = iter(chunks)
    try:
        for event, data in _usage_payloads(decoded_chunks(chunks, encoding), acc):
            if event is not None and data.strip() in (b"", b"[DONE]"):
                continue
            try:
                obj = json.loads(data)
                if event is not None and isinstance(obj, dict):
                    kind = obj.get("type")
                    if kind == "error" or obj.get("error"):
                        acc["stream_error"] = True
                    if kind in ("message_start", "message_delta") or event in (b"message_start", b"message_delta"):
                        acc["message_stop"] = False
                    if kind == "message_stop" or event == b"message_stop":
                        acc["message_stop"] = True
                extract_usage(obj, acc)
            except (ValueError, TypeError, AttributeError, RecursionError):
                acc["usage_decode_error"] = "invalid SSE data" if event is not None else "invalid JSON body"
    except (ValueError, zlib.error) as exc:
        # A decoding failure must not interrupt forwarding or look like zero usage.
        acc["usage_decode_error"] = str(exc)
        for _ in chunks:
            pass
    finally:
        # 已读 token 是费用下限。流内错误和缺少终止帧都不能凭 HTTP 200 视为完整响应。
        if acc.get("stream_error") or acc.get("message_stop") is False:
            acc["incomplete"] = True
    return acc


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def handle_one_request(self):
        # DSH 有时会主动断开（重试/取消），这里安静收场并计数，不再往日志里刷 traceback
        # Windows 上客户端中途断开抛的是 ConnectionAbortedError(10053)，它和 ConnectionResetError 同属
        # ConnectionError 但互不继承；只写前者的结果是正式跑 1300+ 次时 stderr 被 traceback 刷屏（实测冒烟已复现）。
        try:
            super().handle_one_request()
        except (ConnectionError, TimeoutError, OSError):
            self.close_connection = True; self.server.dropped = getattr(self.server, "dropped", 0) + 1

    def handle_error(self, *a):
        self.close_connection = True; self.server.dropped = getattr(self.server, "dropped", 0) + 1

    def _record_log_error(self, ex, rec):
        """审计 RT-07：记账失败显式告警 + fatal + 保留未落盘记录（供收尾补救），绝不伪装成连接 dropped。"""
        srv = self.server
        srv.log_errors = getattr(srv, "log_errors", 0) + 1
        srv.log_error = srv.log_errors
        srv._fatal_pending = True
        srv.last_log_error = repr(ex)[:300]
        if isinstance(rec, dict):
            pend = getattr(srv, "unwritten_records", None)
            if pend is None:
                pend = []; srv.unwritten_records = pend
            pend.append(dict(rec, log_write_failed=repr(ex)[:200]))
        marker = getattr(srv, "error_marker", None)
        if marker:
            try:
                with open(marker, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": time.time(), "error": repr(ex)[:200],
                                        "tag": (rec or {}).get("tag") if isinstance(rec, dict) else None,
                                        "status": (rec or {}).get("status") if isinstance(rec, dict) else None,
                                        "path": (rec or {}).get("path") if isinstance(rec, dict) else None},
                                       ensure_ascii=True) + "\n")
            except Exception:
                pass
        # 发布 fatal 前先关闭错误标记文件；此后读到 fatal 的线程一定能看到完整标记。
        srv.fatal = True
        if not getattr(srv, "_log_error_printed", False):
            srv._log_error_printed = True
            try:
                print(f"[usage_proxy] 记账失败：用量日志写入失败（log={getattr(srv, 'log', None)!r}, {ex!r}）；"
                      "已成功转发的请求未落盘并保存在内存待补救，代理进入 fatal 状态、拒绝新的上游请求",
                      file=sys.stderr, flush=True)
            except Exception:
                pass

    def _account(self, rec):
        """写一条用量记录；写失败在转发路径内显式处理（不让 OSError 冒泡成 dropped）。"""
        try:
            integrity.append_jsonl(self.server.log, rec, ensure_ascii=True, fsync=False)
            return True
        except Exception as ex:
            self._record_log_error(ex, rec)
            return False

    def do_POST(self):
        if self.path == "/__tag":
            n = int(self.headers.get("Content-Length", 0)); raw = self.rfile.read(n) if n else b""
            # 审计 R-08：被测进程也连得到这个端口（env 模式走 NO_PROXY 的 127.0.0.1，docker 走 px<端口>），
            # 不鉴权就能把后续请求记到 null 或别的 rid 名下。令牌只在 runner 进程里。
            want = getattr(self.server, "tag_token", None)
            got = self.headers.get("X-Tag-Token") or ""
            if want and not hmac.compare_digest(str(got), str(want)):
                self.server.tag_rejected = getattr(self.server, "tag_rejected", 0) + 1  # 不写进用量日志（那里每行都是一次请求）
                self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers(); return
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = {}
            tag = body.get("tag") if isinstance(body, dict) else None
            route = body.get("route") if isinstance(body, dict) else None
            if tag and (not isinstance(route, str) or not route.startswith("/") or len(route) != 33):
                self.send_error(400, "missing per-attempt route")
                return
            self.server.binding = (tag, route)
            self.server.tag = tag
            self.send_response(204); self.send_header("Content-Length", "0"); self.end_headers(); return
        self._serve("POST")

    def do_GET(self):
        if self.path == "/__health":
            b = json.dumps({"ok": True}).encode()  # 不回当前标签：被测进程不该知道自己的记账 ID
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if self.path == "/__accounting":
            token = getattr(self.server, "tag_token", None)
            if not token or not hmac.compare_digest(self.headers.get("X-Tag-Token", ""), token):
                self.send_error(403)
                return
            b = json.dumps(drain(self.server), ensure_ascii=True).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        self._serve("GET")

    def _serve(self, method):
        srv = self.server
        with srv.idle:
            if srv.draining:
                self.send_error(503)
                return
            srv.active += 1
        try:
            self._forward(method)
        finally:
            with srv.idle:
                srv.active -= 1
                srv.idle.notify_all()

    def _forward(self, method):
        if getattr(self.server, "fatal", False) or getattr(self.server, "_fatal_pending", False):
            # 记账不可用时不再向上游转发（避免继续产生无法记账的付费请求）
            b = json.dumps({"error": {"type": "proxy_accounting_unavailable",
                                     "message": "usage log write failed; refusing new upstream requests"}}).encode()
            try:
                self.send_response(503); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            except OSError:
                pass
            return
        tag = self.server.tag  # 读取请求体可能阻塞，期间槽的标签可能已切换。
        binding = getattr(self.server, "binding", None)
        if binding is not None:
            tag, route = binding  # tag 和路径必须来自同一快照；清除后也不再接受无前缀请求。
            if not tag or not route or not self.path.startswith(route + "/"):
                self.close_connection = True
                self.send_error(403, "inactive attempt")
                return
            self.path = self.path[len(route):]
        up = urlsplit(self.server.upstream)
        n = int(self.headers.get("Content-Length", 0)); body = self.rfile.read(n) if n else None
        cls = http.client.HTTPSConnection if up.scheme == "https" else http.client.HTTPConnection
        kw = {"context": ssl.create_default_context()} if up.scheme == "https" else {}
        conn = cls(up.hostname, up.port or (443 if up.scheme == "https" else 80), timeout=900, **kw)
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "content-length", "accept-encoding", "connection")}
        hdrs["Host"] = up.netloc
        auth = getattr(self.server, "upstream_auth", None)
        if auth and not any(k.lower() == "authorization" for k in hdrs):
            token = base64.b64encode(f"{auth.get('username', '')}:{auth.get('password', '')}".encode("utf-8")).decode("ascii")
            hdrs["Authorization"] = "Basic " + token
        configured = getattr(self.server, "extra_headers", None) or {}
        extra_hdrs = attempt_headers(configured, route if binding else None)
        # 显式的按答卷分配策略优先于客户端默认会话。普通自定义头仍沿用原来的优先级。
        if any(k.lower() == "x-opencode-session" and v == "{attempt}" for k, v in configured.items()):
            hdrs = {k: v for k, v in hdrs.items() if k.lower() != "x-opencode-session"}
        existing_low = {k.lower() for k in hdrs}
        for hk, hv in extra_hdrs.items():
            if hk.lower() not in existing_low:
                hdrs[hk] = hv
        if getattr(self.server, "inject_usage", False) and body and "/chat/completions" in self.path:
            try:  # 走 OpenAI 兼容网关时，流式默认不带 usage；不注入就无法记账
                o = json.loads(body)
                options = o.get("stream_options") or {}
                if o.get("stream") and isinstance(options, dict) and "include_usage" not in options:
                    o["stream_options"] = {**options, "include_usage": True}
                    body = json.dumps(o).encode()
            except Exception:
                pass
        t0 = time.time()
        started = time.monotonic()
        try:
            conn.request(method, (up.path.rstrip("/") + self.path), body=body, headers=hdrs)
            r = conn.getresponse()
        except Exception as ex:  # 上游连不上：回 502 让 DSH 自己按重试策略处理，并记一笔
            conn.close()
            self._account({"ts": t0, "tag": tag, "path": self.path, "status": 502,
                           "dur_s": round(time.monotonic() - started, 3), "error": repr(ex)[:200]})
            b = json.dumps({"error": {"type": "proxy_upstream_error", "message": repr(ex)}}).encode()
            self.send_response(502); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
            self.end_headers(); self.wfile.write(b)
            return
        acc = {}; upstream_error = None
        try:
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            response_usage(self._relay(r), (r.getheader("Content-Encoding") or "").strip().lower(), acc)
        except Exception as ex:  # 审计 R-01：上游中途断开/超时。上游通常已经计费，这一行必须照写
            upstream_error = ex
            self.close_connection = True  # 不发结束块：让客户端看到的是“没收完”，它会按自己的策略重试
            self.server.dropped = getattr(self.server, "dropped", 0) + 1
        finally:
            conn.close()
            model = None
            try:
                model = json.loads(body or b"{}").get("model")
            except Exception:
                pass
            tool_idx = acc.pop("_tool_idx", ())
            rec = {"ts": t0, "dur_s": round(time.monotonic() - started, 3), "tag": tag, "path": self.path, "status": r.status,
                   "model": model, "tool_calls": len(tool_idx), **acc}
            if upstream_error is not None:
                rec["incomplete"] = True
                rec["upstream_error"] = repr(upstream_error)[:200]
            der = derived_fields(acc)
            if der:
                rec["derived"] = der
            # 保持原先 json.dumps 的 ASCII 转义，Windows 默认代码页也能读含本地化错误信息的日志。
            self._account(rec)

    def _relay(self, response):
        gone = False
        while True:
            chunk = response.read1(65536)
            if not chunk:
                # content-length 声称的长度还没收满上游就关了：http.client 的 read1 只返回 b""、不抛异常，
                # 这里补一个 IncompleteRead，让上层把这次请求记成 incomplete（审计 R-01）
                left = getattr(response, "length", None)
                if left:
                    raise http.client.IncompleteRead(b"", left)
                break
            if not gone:
                try:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                except OSError:
                    gone = True
                    self.server.dropped = getattr(self.server, "dropped", 0) + 1
            yield chunk
        if not gone:
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                self.server.dropped = getattr(self.server, "dropped", 0) + 1

def drain(srv, timeout=10):
    """Stop accepting forwards and collect failures even if the marker volume is unwritable."""
    with srv.idle:
        srv.draining = True
        srv.idle.wait_for(lambda: srv.active == 0, timeout=timeout)
        return {k: getattr(srv, k) for k in ("active", "dropped", "tag_rejected", "log_errors",
                                            "last_log_error", "unwritten_records")}


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # Windows 上地址复用 = 允许两个进程抢同一端口，必须关掉
    daemon_threads = True

    def handle_error(self, request, client_address):
        # 连接级异常（客户端断开/取消）由服务端兜底静默计数；真正的转发错误在 _forward 里已经记进日志
        self.dropped = getattr(self, "dropped", 0) + 1


def start(port, log, upstream="https://api.deepseek.com", inject_usage=False, extra_headers=None, tag_token=None,
          error_marker=None, upstream_auth=None, scoped=False):
    """在后台线程里起一个代理（bench.py 用）。每个代理有自己的“当前题号”，互不串。返回 server，用完调 shutdown()。
    tag_token：/__tag 必须带 X-Tag-Token 头（None = 自动生成一个，放在 srv.tag_token 上给 runner 用）。
    审计 RT-07：启动前先验证用量日志可写，不可写直接抛 OSError 拒绝启动（在付费之前）。"""
    extra_headers = isolation.checked_headers(extra_headers)
    check_log_writable(log)
    safe_upstream, upstream_auth = split_upstream(upstream, upstream_auth)
    srv = Server(("127.0.0.1", port), H)
    _init_server(srv, log, error_marker=error_marker)
    srv.upstream = safe_upstream; srv.upstream_auth = upstream_auth
    srv.tag_token = tag_token or secrets.token_hex(16)
    if scoped:
        srv.binding = (None, None)  # runner 模式在第一份答卷之前也必须拒绝转发
    srv.inject_usage = inject_usage; srv.extra_headers = extra_headers
    try:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    except BaseException:
        srv.server_close()
        raise
    return srv


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True); ap.add_argument("--log", required=True)
    ap.add_argument("--upstream", default="https://api.deepseek.com")
    ap.add_argument("--bind", default="127.0.0.1", help="监听地址；docker 严格模式在容器里用 0.0.0.0")
    ap.add_argument("--inject-usage", action="store_true", help="OpenAI 兼容流式：自动加 stream_options.include_usage 才能记账")
    ap.add_argument("--headers-json", default=None, help="附加转发请求头 JSON 对象（如 OpenRouter/自定义网关头）")
    ap.add_argument("--secrets-file", default=None, help="只读挂载的 secret JSON（headers 与 upstream_auth；docker 严格模式用，避免明文进 argv）")
    ap.add_argument("--error-marker", default=None, help="记账写失败时追加错误标记的文件（docker 模式由 runner 检查）")
    ap.add_argument("--tag-token-env", default=None,
                    help="从这个环境变量读 /__tag 的令牌（不放命令行）；不给则 /__tag 不鉴权（只用于手动调试）")
    a = ap.parse_args()
    try:
        check_log_writable(a.log)
    except OSError as ex:
        print(f"usage proxy 无法写用量日志 {a.log!r}：{ex}", file=sys.stderr); raise SystemExit(2)
    headers = json.loads(a.headers_json) if a.headers_json else {}
    upstream_auth = None
    if a.secrets_file:
        try:
            sec = load_secrets(a.secrets_file)
        except (OSError, ValueError) as ex:
            print(f"usage proxy 读不了 secret 文件 {a.secrets_file!r}：{ex}", file=sys.stderr); raise SystemExit(2)
        headers.update(sec["headers"]); upstream_auth = sec["upstream_auth"]
    try:
        headers = isolation.checked_headers(headers)
    except ValueError as ex:
        ap.error(str(ex))
    safe_upstream, upstream_auth = split_upstream(a.upstream, upstream_auth)
    srv = Server((a.bind, a.port), H); _init_server(srv, a.log, error_marker=a.error_marker)
    srv.upstream = safe_upstream; srv.upstream_auth = upstream_auth
    srv.tag_token = os.environ.get(a.tag_token_env) if a.tag_token_env else None
    if a.tag_token_env:
        srv.binding = (None, None)
    if a.tag_token_env and not srv.tag_token:
        raise SystemExit(f"环境变量 {a.tag_token_env} 为空：拒绝在不鉴权的情况下开代理")
    srv.inject_usage = a.inject_usage
    srv.extra_headers = headers
    print(f"usage proxy :{a.port} -> {safe_upstream}, log {a.log}"); srv.serve_forever()
