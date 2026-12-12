"""Child-side JSON-lines RPC shim for out-of-process (subprocess) memory plugins (H-02, v0.2.2).

Started by ``harness.plugin_isolation.SubprocessPluginAdapter`` as

    python -I subprocess_shim.py

(v0.2.3: no paths on argv — the first stdin line is the bootstrap config {"paths": [...], "spec": "mod:Class"})
in a temporary working directory with a scrubbed environment, normally inside the namespace jail (harness/jail.py).  The plugin object lives only in
this process, so it cannot inspect the harness call stack, argv or memory.  It receives exactly
the raw-dialogue input protocol (role, text, logical time, opaque ids, subject id).

Protocol: one JSON object per line on stdin -> one JSON object per line on stdout.
The plugin's own prints are redirected to stderr so they cannot corrupt the channel.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback


def main() -> int:
    # Python -I ignores PYTHONIOENCODING; the parent always speaks UTF-8.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", action="append", default=[])
    ap.add_argument("--spec", default=None)
    ns = ap.parse_args()
    if ns.spec is None:  # v0.2.3 bootstrap over the pipe (keeps argv free of host paths)
        boot = json.loads(sys.stdin.readline() or "{}")
        ns.path = list(boot.get("paths", []))
        ns.spec = str(boot["spec"])
    for p in reversed(ns.path):
        if p not in sys.path:
            sys.path.insert(0, p)

    proto_out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n")
    sys.stdout = sys.stderr  # plugin prints go to stderr

    from adapters.base import TurnEvent, validate_chunks  # noqa: E402
    local_proxy = None
    if os.environ.get("MB_PRIVATE_NETWORK") == "1":
        from adapters.plugins.local_metering import start_gateway
        local_proxy = start_gateway()

    mod_name, cls_name = ns.spec.split(":", 1)
    mod = __import__(mod_name, fromlist=[cls_name])
    plugin = getattr(mod, cls_name)()

    def reply(obj) -> None:
        proto_out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proto_out.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            op = req.get("op")
            if op == "init":
                m = plugin.metadata()
                reply({"ok": True, "metadata": dict(m.__dict__), "mapping": plugin.get_frozen_state_mapping()})
            elif op == "select_namespace":
                plugin.select_namespace(req["namespace"])
                reply({"ok": True})
            elif op == "reset":
                plugin.reset(req["namespace"])
                reply({"ok": True})
            elif op == "ingest":
                plugin.ingest_turn(TurnEvent(**req["event"]))
                reply({"ok": True})
            elif op == "maintain":
                plugin.trigger_maintenance(req["subject_id"], req["logical_time"])
                reply({"ok": True})
            elif op == "snapshot":
                st = plugin.snapshot_state(req["subject_id"], req["entity"], req["attribute"])
                reply({"ok": True, "state": st})
            elif op == "retrieve":
                chunks = plugin.retrieve(req["subject_id"], req["query"], int(req["budget_tokens"]))
                reply({"ok": True, "chunks": [dict(c.__dict__) for c in validate_chunks(chunks)]})
            elif op == "configure_metering":
                if local_proxy is not None:
                    req["base_url"] = local_proxy
                os.environ["MEM_BENCH_METERING_URL"] = str(req["base_url"])
                os.environ["MEM_BENCH_METERING_TOKEN"] = str(req["token"])
                plugin.configure_metering(req["base_url"], req["token"])
                reply({"ok": True})
            elif op == "shutdown":
                reply({"ok": True})
                break
            else:
                reply({"ok": False, "error": f"unknown op {op!r}"})
        except Exception as exc:  # report, keep serving
            reply({"ok": False, "error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc()[-800:]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
