"""只在 setup 期间接收本机模型 POST，不转发、不存储请求或请求头。"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
import threading
from urllib.parse import urlsplit

import isolation


def exposes_web_tools(request):
    """核对直接工具和 PTC 的工具说明。用户输入不是能力声明。"""
    for tool in request.get("tools") or ():
        if not isinstance(tool, dict):
            continue
        fn = tool.get("function") or tool
        if isinstance(fn, dict) and fn.get("name") in ("web_fetch", "web_search"):
            return True
    text = [request.get("tools"), request.get("system")]
    text.extend(m.get("content") for m in request.get("messages", ())
                if isinstance(m, dict) and m.get("role") in ("system", "developer"))
    # DSH 在新行行首声明 PTC 方法。序列化后换行会变成字面量 \n，
    # 使行首 tools 前面紧邻字母 n，丢失单词边界。直接检查解码后的字段。
    while text:
        part = text.pop()
        if isinstance(part, dict):
            text.extend(part.keys())
            text.extend(part.values())
        elif isinstance(part, list):
            text.extend(part)
        elif isinstance(part, str) and re.search(r"\btools\.web_(?:search|fetch)\b", part):
            return True
    return False


def matches_ptc_shell(req, shell):
    """在模型请求上核实 PTC SDK。只读系统指令，题面里的示例不算声明。"""
    shells = {"pwsh", "fl_bash", "bash"}
    if not isinstance(req, dict) or not isinstance(shell, str) or shell not in shells:
        return False
    tools, messages = req.get("tools"), req.get("messages")
    if (not isinstance(tools, list) or len(tools) != 1 or not isinstance(tools[0], dict)
            or tools[0].get("type") != "function" or not isinstance(messages, list)):
        return False
    function = tools[0].get("function")
    if not isinstance(function, dict) or function.get("name") != "run_code":
        return False
    names = set()
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("system", "developer"):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            parts = [p.get("text") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        else:
            parts = [content]
        for part in parts:
            if isinstance(part, str):
                names.update(re.findall(r"(?m)^[ \t]*tools\.(\w+):[ \t]*\(", part))
    return names & shells == {shell}


@contextmanager
def endpoint(cfg, shell=None):
    """主请求必须带本次提示词，辅助请求（如自动生成标题）不能替它通过。"""
    spec = isolation.provider_spec(cfg)
    model = cfg.get("model") or spec["default_model"]
    prompt = "ok-" + secrets.token_hex(12)
    marker = "local-check-" + secrets.token_hex(12)
    received = threading.Event()
    received.web_exposed = False
    path = isolation.model_path(spec)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.connection.settimeout(5)
            valid = False
            try:
                size = int(self.headers.get("Content-Length", 0))
                if 0 < size <= 8 * 1024 * 1024 and urlsplit(self.path).path == path:
                    req = json.loads(self.rfile.read(size))
                    valid = (isinstance(req, dict) and req.get("model") == model
                             and isinstance(req.get("messages"), list)
                             and any(isinstance(m, dict) and m.get("role") == "user"
                                     and prompt in json.dumps(m.get("content")) for m in req["messages"]))
                    if valid and exposes_web_tools(req):
                        received.web_exposed = True
                    if valid and shell:
                        valid = matches_ptc_shell(req, shell)
            except (ValueError, OSError, RecursionError):
                valid = False
            if valid:
                received.set()
            # 不可重试的模拟错误，确认启动器收到了本机的响应，不依赖各 SDK 的连接失败文案。
            body = json.dumps({"type": "error", "error": {"type": "invalid_request_error",
                               "message": marker if valid else "unmatched local request"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield isolation.base_url(cfg, server.server_port, False), prompt, marker, received
        finally:
            server.shutdown()
            thread.join()


def docker_transport_error(stdout):
    """--network none 容器不能访问宿主回环；兼容 DSH 0.2.2-rc 的结构化终态。"""
    for line in reversed((stdout or "").splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "final":
            reason = event.get("reason")
            return (isinstance(reason, dict) and reason.get("kind") == "error"
                    and isinstance(reason.get("error"), dict) and reason["error"].get("code") == "TRANSPORT")
    return False
