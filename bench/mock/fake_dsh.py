#!/usr/bin/env python3
"""模拟 dsh 命令行（只在演练里用）：不启动真模型，但把 runner 依赖的每条契约都做出来。

  --version                                       打印版本
  --profile P --from-default-profile headless --dump-config   建 profile（DSH_HOME/profiles/P）并打印合成配置
  plugin --profile P add NAME                     把插件写进 profile 的 package.json
  --profile P --patch f... --json "<prompt>"      读覆盖层里的 baseURL 发一次请求，回写 --json 事件流，
                                                  并按题目类型把答案写进当前目录

演练用环境变量（runner 会清洗环境变量，所以这些都通过命令行传）：
  --repo <演练根目录> --mode right|wrong|mixed
"""
import hashlib, json, os, re, sys, urllib.error, urllib.request

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def args_of(argv):
    o = {"patches": []}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--patch":
            o["patches"].append(argv[i + 1]); i += 2; continue
        if a in ("--profile", "--from-default-profile", "--json", "--repo", "--mode", "--plugin"):
            o[a.lstrip("-").replace("-", "_")] = argv[i + 1]; i += 2; continue
        if a.startswith("--"):
            o[a.lstrip("-").replace("-", "_")] = True; i += 1; continue
        o.setdefault("_pos", []).append(a); i += 1
    return o


def home_profiles():
    return os.path.join(os.environ.get("DSH_HOME", os.path.expanduser("~/.dsh")), "profiles")


def write_profile(prof, add_plugin=None):
    d = os.path.join(home_profiles(), prof); os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "package.json")
    meta = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {"name": prof, "dependencies": {}}
    meta.setdefault("dependencies", {})
    if add_plugin:
        meta["dependencies"][add_plugin] = "0.2.5"
    json.dump(meta, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return meta


def merged_config(o):
    """把覆盖层拼成“合成配置”：真 dsh 打印的是合成后的 YAML，这里等价地把各层内容连起来。"""
    meta = write_profile(o.get("profile") or "default")
    out = ["# mock synthesized config (profile=%s)" % (o.get("profile") or "default"),
           json.dumps(meta, ensure_ascii=False)]
    for p in o["patches"]:
        out.append("# ---- patch: %s" % os.path.basename(p))
        out.append(open(p, encoding="utf-8").read())
    return "\n".join(out)


def base_url(o):
    for p in o["patches"]:
        m = re.search(r"baseURL:\s*(\S+)", open(p, encoding="utf-8").read())
        if m:
            return m.group(1).strip("'\"")
    return None


def _repo_from_sidecar():
    """演练把模拟 dsh 放在测试包外面（运行路径不在包内，doctor 才不会报疑似偷看）；
    包根目录不再出现在启动命令行里，而是写在脚本旁边的 repo.txt。"""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "repo.txt")
    try:
        return open(p, encoding="utf-8").read().strip() or None
    except OSError:
        return None


def _inputs(root):
    files = {}
    for here, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("node_modules", "__pycache__", ".git")]
        for name in names:
            p = os.path.join(here, name)
            with open(p, "rb") as f:
                files[os.path.relpath(p, root)] = hashlib.sha256(f.read()).digest()
    return files


def find_task(repo, prompt):
    sys.path.insert(0, os.path.join(repo, "bench"))
    import prompting
    matches = []
    for tid in sorted(os.listdir(os.path.join(repo, "tasks"))):
        tp = os.path.join(repo, "tasks", tid, "task.json")
        if not os.path.isfile(tp):
            continue
        t = json.load(open(tp, encoding="utf-8"))
        if prompting.render(t) == prompt or prompting.revision(t) == prompt:
            if "revision_prompt" in t:
                t["_is_revision"] = prompting.revision(t) == prompt
            matches.append(t)
    if len(matches) > 1:
        inputs = _inputs(os.getcwd())
        matches = [t for t in matches if _inputs(os.path.join(repo, "tasks", t["task_id"], "workspace")) == inputs]
    if len(matches) != 1:
        raise ValueError(f"模拟器按题面和输入应唯一匹配，实际匹配 {len(matches)} 题")
    return matches[0]


def write_answer(repo, task, mode):
    """按模式伪造一份答卷：right 全对、wrong 全错、mixed 按题目哈希固定正负样本。
    标准答案由 selftest.oracle() 现造（和判分自检同一套逻辑），所以 mcq/整数/全部自建题型都能造出来。"""
    if task is None:
        return
    tid = task["task_id"]
    h = int(hashlib.sha256(tid.encode()).hexdigest(), 16)
    if mode == "wrong":
        right = False
    elif mode == "right":
        right = True
    else:
        b = h % 10  # 约 70% 直接做对，20% 再按哈希二选一，10% 直接做错
        # 固定题级抽签，重跑不因进程时钟和启动顺序改变校准题单。
        right = b < 7 or (b in (7, 8) and (h // 10) % 2 == 0)
    if not right:
        return
    sys.path.insert(0, os.path.join(repo, "bench"))
    import answers, selftest
    with answers.view(os.path.join(repo, "tasks", tid)) as v:
        if "revision_prompt" in task:
            phase = "revision" if task["_is_revision"] else "draft"
            with open(os.path.join(v, "hidden", "expected.json"), encoding="utf-8") as f:
                obj = json.load(f)["json"][phase]
            with open("result.json" if phase == "revision" else "draft.json", "w", encoding="utf-8") as f:
                json.dump(obj, f)
            return
        selftest.oracle(json.load(open(os.path.join(v, "task.json"), encoding="utf-8")), v, os.getcwd())


def call_model(url, prompt):
    body = json.dumps({"model": "deepseek-flash", "max_tokens": 512, "stream": True,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    req = urllib.request.Request(url.rstrip("/") + "/v1/messages", data=body, headers={"Content-Type": "application/json"}, method="POST")
    usage = {}
    with OPEN.open(req, timeout=120) as r:
        for line in r:
            line = line.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:])
            except Exception:
                continue
            u = (ev.get("message") or {}).get("usage") or ev.get("usage") or {}
            for k, v in u.items():
                if isinstance(v, int):
                    usage[k] = v
    return usage


def is_ptc_arm(o):
    blob = "\n".join(open(p, encoding="utf-8").read() for p in o["patches"] if os.path.exists(p))
    return "tool-executor-ptc" in blob and "disabled: false" in blob


def main():
    a = args_of(sys.argv[1:])
    if a.get("version"):
        print("mock-dsh 0.2.1-rc.5"); return 0
    pos = a.get("_pos") or []
    if pos and pos[0] == "plugin":  # dsh plugin --profile P add NAME
        prof = a.get("profile"); name = pos[-1]
        write_profile(prof, add_plugin=name); print(f"added {name} to {prof}"); return 0
    if a.get("dump_config"):
        print(merged_config(a)); return 0
    prompt = a.get("json")
    if not prompt:
        print("mock-dsh: nothing to do", file=sys.stderr); return 2
    repo = a.get("repo") or _repo_from_sidecar() or "."
    url = base_url(a)
    ev = [{"type": "status", "ts": 0}]
    if url:
        try:
            u = call_model(url, prompt)
        except urllib.error.HTTPError as ex:
            print(json.dumps({"type": "error", "error": ex.read(2048).decode("utf-8", "replace")})); return 1
        except Exception as ex:
            print(json.dumps({"type": "error", "error": repr(ex)[:200]})); return 1
        ptc = is_ptc_arm(a)
        h = int(hashlib.sha256(prompt.encode("utf-8", "replace")).hexdigest()[:8], 16)
        tname = "run_code" if ptc else "read"
        ev.append({"type": "tool_use", "callId": "c1", "toolName": tname,
                   "args": {"path": "data/input.txt"}, "ts": 1000.0})
        res_txt = "ok"
        if (h % 3) == 0:
            res_txt = "head... [... 12400 chars pruned; full output: spill/pruned/mock-1.txt ] ...tail"
        ev.append({"type": "tool_result", "callId": "c1", "toolName": tname,
                   "durationMs": 42.0 if ptc else 18.5, "content": res_txt, "ts": 1000.04})
        if (h % 3) == 0 and not ptc:
            # 模拟原生臂裁切后发生一次重读返工，便于演练验证裁切返工归因链路
            ev.append({"type": "tool_use", "callId": "c2", "toolName": "read",
                       "args": {"path": "data/input.txt"}, "ts": 1000.10})
            ev.append({"type": "tool_result", "callId": "c2", "toolName": "read",
                       "durationMs": 14.0, "content": "reread ok", "ts": 1000.114})
        if (h % 5) == 0:
            ev.append({"type": "compaction/start", "ts": 1000.2})
            ev.append({"type": "compaction/end", "durationMs": 650.0, "ts": 1000.85})
        ev.append({"type": "status", "ts": 1001.0})
        ev.append({"type": "final", "usage": {"inputTokens": u.get("input_tokens", 0),
                                              "cacheReadTokens": u.get("cache_read_input_tokens", 0),
                                              "outputTokens": u.get("output_tokens", 0),
                                              "totalTokens": u.get("input_tokens", 0) + u.get("output_tokens", 0)}})
    for e in ev:
        print(json.dumps(e, ensure_ascii=False))
    # 只在三臂演练的临时覆盖层中出现。空答卷仍发相同模型请求，用来独立检查分差与费用。
    empty = any("mockResponse: empty" in open(p, encoding="utf-8").read() for p in a["patches"])
    write_answer(repo, find_task(repo, prompt), "wrong" if empty else a.get("mode") or "mixed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
