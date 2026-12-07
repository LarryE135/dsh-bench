#!/usr/bin/env python3
"""独立审计脚本：不读标准答案，独立修复 6 道 code-repo-* 工程题与求解 4 道 pipe-batch-* 管线题，
验证：1）未修改的起始代码在隐藏验收测试上必败（且基础 smoke 测试本身可跑通）；2）独立解在判分器上 10/10 全过。
用法：python tools/audit_plugin_exec.py"""
import csv
import decimal
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "bench"))
import grade  # noqa: E402


def fix_ledger(d):
    open(os.path.join(d, "ledger", "rates.py"), "w", encoding="utf-8").write(
        "from decimal import Decimal\n"
        "from .errors import RateNotFoundError\n\n"
        "class RateTable:\n"
        "    def __init__(self, base_currency='USD'):\n"
        "        self.base_currency = base_currency\n"
        "        self._rows = []\n\n"
        "    def add_rate(self, currency, effective_date, rate):\n"
        "        self._rows.append((currency, str(effective_date), Decimal(str(rate))))\n\n"
        "    def get_rate(self, currency, on_date):\n"
        "        if currency == self.base_currency:\n"
        "            return Decimal('1')\n"
        "        cands = [(dt, rate) for cur, dt, rate in self._rows if cur == currency and dt <= str(on_date)]\n"
        "        if not cands:\n"
        "            raise RateNotFoundError(f'no rate for {currency} on {on_date}')\n"
        "        cands.sort(key=lambda x: x[0])\n"
        "        return cands[-1][1]\n"
    )
    open(os.path.join(d, "ledger", "validator.py"), "w", encoding="utf-8").write(
        "from decimal import Decimal\n"
        "from .errors import BalanceError\n\n"
        "def validate_lines(lines, base_lines):\n"
        "    if not lines:\n"
        "        raise BalanceError('empty journal')\n"
        "    for item in lines:\n"
        "        if Decimal(str(item.amount)) <= 0:\n"
        "            raise BalanceError('non-positive amount')\n"
        "        if item.side not in ('DEBIT', 'CREDIT'):\n"
        "            raise BalanceError(f'invalid side {item.side}')\n"
        "    debit = sum((amt for _, side, amt in base_lines if side == 'DEBIT'), Decimal('0'))\n"
        "    credit = sum((amt for _, side, amt in base_lines if side == 'CREDIT'), Decimal('0'))\n"
        "    if debit != credit:\n"
        "        raise BalanceError(f'unbalanced: {debit} != {credit}')\n"
    )
    open(os.path.join(d, "ledger", "engine.py"), "w", encoding="utf-8").write(
        "from decimal import Decimal, ROUND_HALF_UP\n"
        "from .errors import JournalStateError\n"
        "from .models import JournalEntry, LineItem\n"
        "from .store import JournalStore\n"
        "from .validator import validate_lines\n\n"
        "class LedgerEngine:\n"
        "    def __init__(self, rate_table, store=None):\n"
        "        self.rates = rate_table\n"
        "        self.store = store or JournalStore()\n\n"
        "    def to_base(self, amount, currency, on_date):\n"
        "        rate = self.rates.get_rate(currency, on_date)\n"
        "        return (Decimal(str(amount)) * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)\n\n"
        "    def post_journal(self, tx_id, on_date, lines):\n"
        "        existing = self.store.get(tx_id)\n"
        "        if existing is not None:\n"
        "            if existing.reversed_by:\n"
        "                raise JournalStateError(f'already reversed: {tx_id}')\n"
        "            return existing\n"
        "        base_lines = [(ln.account, ln.side, self.to_base(ln.amount, ln.currency, on_date)) for ln in lines]\n"
        "        validate_lines(lines, base_lines)\n"
        "        entry = JournalEntry(tx_id=tx_id, on_date=on_date, lines=list(lines), base_lines=base_lines)\n"
        "        self.store.save(entry)\n"
        "        return entry\n\n"
        "    def reverse_journal(self, tx_id, rev_tx_id, on_date):\n"
        "        orig = self.store.get(tx_id)\n"
        "        if orig is None or orig.reversed_by:\n"
        "            raise JournalStateError(f'cannot reverse {tx_id}')\n"
        "        flipped = [\n"
        "            LineItem(account=ln.account, side=('CREDIT' if ln.side == 'DEBIT' else 'DEBIT'),\n"
        "                     amount=ln.amount, currency=ln.currency)\n"
        "            for ln in orig.lines\n"
        "        ]\n"
        "        rev = self.post_journal(rev_tx_id, on_date, flipped)\n"
        "        orig.reversed_by = rev_tx_id\n"
        "        return rev\n\n"
        "    def account_balance(self, account):\n"
        "        total = Decimal('0.00')\n"
        "        for entry in self.store.all_entries():\n"
        "            for acc, side, amt in entry.base_lines:\n"
        "                if acc == account:\n"
        "                    total += amt if side == 'DEBIT' else -amt\n"
        "        return total\n"
    )


def fix_scheduler(d):
    open(os.path.join(d, "sched", "graph.py"), "w", encoding="utf-8").write(
        "from .errors import CycleError, SchedulerError\n\n"
        "def validate_dag(deps):\n"
        "    for node, parents in deps.items():\n"
        "        for p in parents:\n"
        "            if p not in deps:\n"
        "                raise SchedulerError(f'unknown dep {p}')\n"
        "    state = {}\n"
        "    def dfs(u):\n"
        "        state[u] = 1\n"
        "        for p in deps.get(u, ()):\n"
        "            if state.get(p) == 1:\n"
        "                raise CycleError(f'cycle involving {u}->{p}')\n"
        "            if state.get(p, 0) == 0:\n"
        "                dfs(p)\n"
        "        state[u] = 2\n"
        "    for n in deps:\n"
        "        if state.get(n, 0) == 0:\n"
        "            dfs(n)\n"
        "    return True\n"
    )
    open(os.path.join(d, "sched", "retry.py"), "w", encoding="utf-8").write(
        "from .errors import FatalTaskError\n\n"
        "def run_with_retry(fn, max_retries=0):\n"
        "    attempts = 0\n"
        "    last_err = None\n"
        "    while attempts <= max_retries:\n"
        "        attempts += 1\n"
        "        try:\n"
        "            return fn(), attempts\n"
        "        except FatalTaskError:\n"
        "            raise\n"
        "        except Exception as ex:\n"
        "            last_err = ex\n"
        "    raise last_err\n"
    )
    open(os.path.join(d, "sched", "runner.py"), "w", encoding="utf-8").write(
        "from .graph import validate_dag\n"
        "from .pool import WorkerPool\n"
        "from .retry import run_with_retry\n"
        "from .state import TaskStatus\n\n"
        "class DAGRunner:\n"
        "    def __init__(self, capacity=4):\n"
        "        self.pool = WorkerPool(capacity)\n"
        "        self.tasks = {}\n"
        "        self.deps = {}\n"
        "        self.retries = {}\n"
        "        self.status = {}\n"
        "        self.attempts = {}\n\n"
        "    def add_task(self, name, fn, deps=(), max_retries=0):\n"
        "        self.tasks[name] = fn\n"
        "        self.deps[name] = list(deps)\n"
        "        self.retries[name] = max_retries\n"
        "        self.status[name] = TaskStatus.PENDING\n"
        "        self.attempts[name] = 0\n\n"
        "    def _cancel_downstream(self):\n"
        "        changed = True\n"
        "        while changed:\n"
        "            changed = False\n"
        "            for n, st in list(self.status.items()):\n"
        "                if st == TaskStatus.PENDING and any(self.status[p] in (TaskStatus.FAILED, TaskStatus.CANCELLED) for p in self.deps[n]):\n"
        "                    self.status[n] = TaskStatus.CANCELLED\n"
        "                    changed = True\n\n"
        "    def run_all(self):\n"
        "        validate_dag(self.deps)\n"
        "        results = {}\n"
        "        while True:\n"
        "            self._cancel_downstream()\n"
        "            ready = [n for n, st in self.status.items()\n"
        "                     if st == TaskStatus.PENDING and all(self.status[p] == TaskStatus.SUCCESS for p in self.deps[n])]\n"
        "            if not ready:\n"
        "                break\n"
        "            for name in sorted(ready):\n"
        "                self.status[name] = TaskStatus.RUNNING\n"
        "                self.pool.acquire()\n"
        "                try:\n"
        "                    val, att = run_with_retry(self.tasks[name], self.retries[name])\n"
        "                    self.attempts[name] = att\n"
        "                    results[name] = val\n"
        "                    self.status[name] = TaskStatus.SUCCESS\n"
        "                except Exception:\n"
        "                    self.status[name] = TaskStatus.FAILED\n"
        "                finally:\n"
        "                    self.pool.release()\n"
        "        self._cancel_downstream()\n"
        "        return results\n"
    )


def fix_acl(d):
    open(os.path.join(d, "acl", "matcher.py"), "w", encoding="utf-8").write(
        "def match_resource(pattern, resource):\n"
        "    if pattern == '*':\n"
        "        return True\n"
        "    if pattern.endswith('/*'):\n"
        "        base = pattern[:-2]\n"
        "        return resource == base or resource.startswith(base + '/')\n"
        "    if pattern.endswith(':*'):\n"
        "        return resource.startswith(pattern[:-1])\n"
        "    if pattern.endswith('*'):\n"
        "        base = pattern[:-1]\n"
        "        return resource == base or resource.startswith(base + '/') or resource.startswith(base + ':')\n"
        "    return pattern == resource\n"
    )
    open(os.path.join(d, "acl", "roles.py"), "w", encoding="utf-8").write(
        "class RoleRegistry:\n"
        "    def __init__(self):\n"
        "        self._parents = {}\n\n"
        "    def define(self, role, parents=()):\n"
        "        self._parents[role] = list(parents)\n\n"
        "    def expand(self, roles):\n"
        "        visited, stack = set(), list(roles)\n"
        "        while stack:\n"
        "            r = stack.pop()\n"
        "            if r in visited:\n"
        "                continue\n"
        "            visited.add(r)\n"
        "            stack.extend(self._parents.get(r, ()))\n"
        "        return visited\n"
    )
    open(os.path.join(d, "acl", "evaluator.py"), "w", encoding="utf-8").write(
        "from .matcher import match_resource\n\n"
        "class Evaluator:\n"
        "    def __init__(self, registry, rules):\n"
        "        self.registry = registry\n"
        "        self.rules = list(rules)\n\n"
        "    def is_allowed(self, roles, action, resource):\n"
        "        effective = self.registry.expand(roles)\n"
        "        allowed = False\n"
        "        for rule in self.rules:\n"
        "            if rule.role not in effective or rule.action not in ('*', action):\n"
        "                continue\n"
        "            if not match_resource(rule.resource, resource):\n"
        "                continue\n"
        "            if rule.effect == 'DENY':\n"
        "                return False\n"
        "            if rule.effect == 'ALLOW':\n"
        "                allowed = True\n"
        "        return allowed\n"
    )


def fix_cache(d):
    open(os.path.join(d, "kvcache", "lru.py"), "w", encoding="utf-8").write(
        "from collections import OrderedDict\n\n"
        "class LRUBucket:\n"
        "    def __init__(self, capacity):\n"
        "        self.capacity = capacity\n"
        "        self.data = OrderedDict()\n\n"
        "    def peek(self, key):\n"
        "        return self.data.get(key)\n\n"
        "    def get(self, key):\n"
        "        if key not in self.data:\n"
        "            return None\n"
        "        self.data.move_to_end(key)\n"
        "        return self.data[key]\n\n"
        "    def put(self, key, entry):\n"
        "        if key in self.data:\n"
        "            self.data.move_to_end(key)\n"
        "        elif len(self.data) >= self.capacity:\n"
        "            self.data.popitem(last=False)\n"
        "        self.data[key] = entry\n\n"
        "    def delete(self, key):\n"
        "        return self.data.pop(key, None) is not None\n\n"
        "    def keys(self):\n"
        "        return list(self.data.keys())\n"
    )
    open(os.path.join(d, "kvcache", "namespace.py"), "w", encoding="utf-8").write(
        "def match_namespace(key, ns):\n"
        "    return key == ns or key.startswith(ns + ':')\n"
    )
    open(os.path.join(d, "kvcache", "service.py"), "w", encoding="utf-8").write(
        "from .clock import ManualClock\n"
        "from .entry import Entry\n"
        "from .lru import LRUBucket\n"
        "from .namespace import match_namespace\n\n"
        "class CacheService:\n"
        "    def __init__(self, capacity=64, clock=None):\n"
        "        self.clock = clock or ManualClock()\n"
        "        self.bucket = LRUBucket(capacity)\n\n"
        "    def _expired(self, entry):\n"
        "        return entry.expires_at is not None and entry.expires_at <= self.clock.now()\n\n"
        "    def _purge_expired(self):\n"
        "        for k in self.bucket.keys():\n"
        "            e = self.bucket.peek(k)\n"
        "            if e is not None and self._expired(e):\n"
        "                self.bucket.delete(k)\n\n"
        "    def set(self, key, value, ttl=None):\n"
        "        self._purge_expired()\n"
        "        exp = (self.clock.now() + float(ttl)) if ttl is not None else None\n"
        "        self.bucket.put(key, Entry(value=value, expires_at=exp))\n\n"
        "    def get(self, key):\n"
        "        entry = self.bucket.peek(key)\n"
        "        if entry is None:\n"
        "            return None\n"
        "        if self._expired(entry):\n"
        "            self.bucket.delete(key)\n"
        "            return None\n"
        "        return self.bucket.get(key).value\n\n"
        "    def invalidate_namespace(self, ns):\n"
        "        removed = 0\n"
        "        for k in self.bucket.keys():\n"
        "            if match_namespace(k, ns):\n"
        "                if self.bucket.delete(k):\n"
        "                    removed += 1\n"
        "        return removed\n"
    )


def fix_query(d):
    open(os.path.join(d, "tabquery", "sorter.py"), "w", encoding="utf-8").write(
        "def sort_rows(rows, order_by):\n"
        "    out = list(rows)\n"
        "    for col, desc in reversed(order_by or []):\n"
        "        non_null = [r for r in out if r.get(col) is not None]\n"
        "        nulls = [r for r in out if r.get(col) is None]\n"
        "        non_null.sort(key=lambda r: r.get(col), reverse=bool(desc))\n"
        "        out = non_null + nulls\n"
        "    return out\n"
    )
    open(os.path.join(d, "tabquery", "aggregates.py"), "w", encoding="utf-8").write(
        "def compute_agg(spec, group_rows):\n"
        "    op, col = spec\n"
        "    if op == 'count':\n"
        "        if col == '*':\n"
        "            return len(group_rows)\n"
        "        return sum(1 for r in group_rows if r.get(col) is not None)\n"
        "    vals = [r.get(col) for r in group_rows if r.get(col) is not None]\n"
        "    if op == 'sum':\n"
        "        return sum(vals) if vals else None\n"
        "    if op == 'avg':\n"
        "        return (sum(vals) / len(vals)) if vals else None\n"
        "    raise ValueError(f'unknown agg {op}')\n"
    )
    open(os.path.join(d, "tabquery", "engine.py"), "w", encoding="utf-8").write(
        "from .grouper import group_and_aggregate\n"
        "from .sorter import sort_rows\n\n"
        "class QueryEngine:\n"
        "    def execute(self, rows, where=None, group_by=None, aggs=None, having=None, order_by=None):\n"
        "        cur = [r for r in rows if where(r)] if where else list(rows)\n"
        "        if group_by is not None:\n"
        "            cur = group_and_aggregate(cur, group_by, aggs)\n"
        "        if having:\n"
        "            cur = [r for r in cur if having(r)]\n"
        "        if order_by:\n"
        "            cur = sort_rows(cur, order_by)\n"
        "        return cur\n"
    )


def fix_migrate(d):
    open(os.path.join(d, "cfgmig", "planner.py"), "w", encoding="utf-8").write(
        "from .errors import MigrationPathError\n\n"
        "def plan_path(registry, current_ver, target_ver):\n"
        "    if current_ver == target_ver:\n"
        "        return []\n"
        "    steps, cur, seen = [], current_ver, {current_ver}\n"
        "    while cur != target_ver:\n"
        "        nxt = registry.next_step(cur)\n"
        "        if nxt is None or nxt[0] in seen:\n"
        "            raise MigrationPathError(f'no path {current_ver} -> {target_ver}')\n"
        "        steps.append((cur, nxt[0], nxt[1]))\n"
        "        cur = nxt[0]\n"
        "        seen.add(cur)\n"
        "    return steps\n"
    )
    open(os.path.join(d, "cfgmig", "checksum.py"), "w", encoding="utf-8").write(
        "import hashlib, json\n\n"
        "def canonical_checksum(obj):\n"
        "    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')\n"
        "    return hashlib.sha256(raw).hexdigest()\n"
    )
    open(os.path.join(d, "cfgmig", "executor.py"), "w", encoding="utf-8").write(
        "import copy, json, os\n"
        "from .planner import plan_path\n\n"
        "class Migrator:\n"
        "    def __init__(self, registry):\n"
        "        self.registry = registry\n\n"
        "    def migrate_file(self, path, target_ver, dry_run=False):\n"
        "        with open(path, encoding='utf-8') as f:\n"
        "            data = json.load(f)\n"
        "        cur = copy.deepcopy(data)\n"
        "        steps = plan_path(self.registry, cur['version'], target_ver)\n"
        "        for _src, dst, fn in steps:\n"
        "            cur = fn(cur)\n"
        "            cur['version'] = dst\n"
        "        if not dry_run:\n"
        "            tmp = str(path) + '.tmp'\n"
        "            with open(tmp, 'w', encoding='utf-8') as f:\n"
        "                json.dump(cur, f, ensure_ascii=False, indent=2)\n"
        "            os.replace(tmp, path)\n"
        "        return cur\n"
    )


def solve_logagg(d):
    rx = re.compile(r"svc=(\S+)\s+status=(\d+)\s+latency_ms=(\d+)")
    stats = defaultdict(lambda: {"lat": [], "e5": 0, "errs": Counter()})
    for fp in glob.glob(os.path.join(d, "logs", "prod", "*", "*.log")):
        txt = open(fp, encoding="utf-8-sig").read()
        for ln in txt.splitlines():
            m = rx.search(ln)
            if not m:
                continue
            s, code, lat = m[1], int(m[2]), int(m[3])
            stats[s]["lat"].append(lat)
            if code >= 500:
                stats[s]["e5"] += 1
            if code >= 400:
                stats[s]["errs"][code] += 1
    rows = [["service", "req_count", "err_5xx", "p95_ms", "top_err_code"]]
    for s in sorted(stats):
        lats = sorted(stats[s]["lat"])
        p95 = lats[math.ceil(0.95 * len(lats)) - 1]
        errs = stats[s]["errs"]
        top = str(sorted(errs, key=lambda c: (-errs[c], c))[0]) if errs else "NONE"
        rows.append([s, str(len(lats)), str(stats[s]["e5"]), str(p95), top])
    with open(os.path.join(d, "service_metrics.csv"), "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


def solve_cfgdiff(d):
    a_root = os.path.join(d, "snap_a")
    b_root = os.path.join(d, "snap_b")
    drifts = []
    for dp, _, fs in os.walk(a_root):
        for fn in fs:
            ap = os.path.join(dp, fn)
            rel = os.path.relpath(ap, a_root).replace(os.sep, "/")
            bp = os.path.join(b_root, rel)
            ja = json.load(open(ap, encoding="utf-8"))
            jb = json.load(open(bp, encoding="utf-8"))
            for k in sorted(set(ja) | set(jb)):
                if k not in ja:
                    drifts.append([rel, k, "ADDED", "", str(jb[k])])
                elif k not in jb:
                    drifts.append([rel, k, "REMOVED", str(ja[k]), ""])
                elif ja[k] != jb[k]:
                    drifts.append([rel, k, "CHANGED", str(ja[k]), str(jb[k])])
    drifts.sort(key=lambda r: (r[0], r[1]))
    with open(os.path.join(d, "drift_report.csv"), "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows([["path", "key", "kind", "old_val", "new_val"]] + drifts)


def solve_codeindex(d):
    todo_rx = re.compile(r"^\s*(?:#|//)\s*TODO\(([a-z]+),\s*(P[12])\)")
    imp_rx = re.compile(r"^\s*(?:from\s+pkg\.(\w+)\s+import|import\s+pkg\.(\w+))")
    by_owner = defaultdict(lambda: {"P1": 0, "P2": 0})
    fan = Counter()
    for dp, _, fs in os.walk(os.path.join(d, "src")):
        for fn in fs:
            if not fn.endswith((".py", ".js")):
                continue
            for ln in open(os.path.join(dp, fn), encoding="utf-8"):
                m = todo_rx.match(ln)
                if m:
                    by_owner[m[1]][m[2]] += 1
                if fn.endswith(".py"):
                    im = imp_rx.match(ln)
                    if im:
                        fan[im[1] or im[2]] += 1
    top5 = [k for k, _ in sorted(fan.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    out = {
        "total_p1": sum(v["P1"] for v in by_owner.values()),
        "total_p2": sum(v["P2"] for v in by_owner.values()),
        "by_owner": dict(by_owner),
        "top5_modules": top5,
    }
    json.dump(out, open(os.path.join(d, "code_audit.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def solve_reconcile(d):
    latest = {}
    for fp in glob.glob(os.path.join(d, "settlements", "*", "*.csv")):
        for r in csv.DictReader(open(fp, encoding="utf-8-sig")):
            oid = r["order_id"]
            rev = int(r["rev"])
            upd = r["updated_at"]
            prev = latest.get(oid)
            if prev is None or (rev, upd) > (prev[0], prev[1]):
                cents = int((decimal.Decimal(r["amount"]) * 100).to_integral_exact())
                latest[oid] = (rev, upd, r["channel"], r["currency"], r["kind"], cents, r["status"])
    agg = defaultdict(lambda: [0, 0])
    for _oid, (_rev, _upd, ch, cur, kind, cents, st) in latest.items():
        if st == "VOID":
            continue
        agg[(ch, cur)][0] += 1
        agg[(ch, cur)][1] += cents if kind == "CAPTURE" else -cents
    rows = [["channel", "currency", "valid_orders", "net_amount"]]
    for (ch, cur), v in sorted(agg.items()):
        rows.append([ch, cur, str(v[0]), f"{v[1] / 100:.2f}"])
    with open(os.path.join(d, "reconciled.csv"), "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


SOLVERS = {
    "code-repo-ledger-0": fix_ledger,
    "code-repo-scheduler-0": fix_scheduler,
    "code-repo-acl-0": fix_acl,
    "code-repo-cache-0": fix_cache,
    "code-repo-query-0": fix_query,
    "code-repo-migrate-0": fix_migrate,
    "pipe-batch-logagg-0": solve_logagg,
    "pipe-batch-cfgdiff-0": solve_cfgdiff,
    "pipe-batch-codeindex-0": solve_codeindex,
    "pipe-batch-reconcile-0": solve_reconcile,
}


def main():
    bad = 0
    for tid, solver in SOLVERS.items():
        tdir = os.path.join(ROOT, "tasks", tid)
        if not os.path.isdir(tdir):
            print(f"MISSING {tid}")
            bad += 1
            continue
        # 1. Starter must fail hidden acceptance tests (and smoke tests on code-repo-* must pass)
        d0 = tempfile.mkdtemp(prefix="dshb_plug0_")
        try:
            shutil.rmtree(d0)
            shutil.copytree(os.path.join(tdir, "workspace"), d0)
            if tid.startswith("code-repo-"):
                sm = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_smoke.py"],
                                    cwd=d0, capture_output=True, text=True)
                if sm.returncode != 0:
                    print(f"SMOKE_FAIL starter {tid}: {sm.stdout} {sm.stderr}")
                    bad += 1
            r0 = grade.grade(tdir, d0)
            if r0["pass"] or "grader_error" in (r0.get("detail") or {}):
                print(f"STARTER_BAD {tid}: {r0}")
                bad += 1
        finally:
            shutil.rmtree(d0, ignore_errors=True)

        # 2. Independent solver must pass hidden acceptance tests (and smoke tests)
        d1 = tempfile.mkdtemp(prefix="dshb_plug1_")
        try:
            shutil.rmtree(d1)
            shutil.copytree(os.path.join(tdir, "workspace"), d1)
            solver(d1)
            if tid.startswith("code-repo-"):
                sm = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_smoke.py"],
                                    cwd=d1, capture_output=True, text=True)
                if sm.returncode != 0:
                    print(f"SMOKE_FAIL solved {tid}: {sm.stdout} {sm.stderr}")
                    bad += 1
            r1 = grade.grade(tdir, d1)
            print(f"{tid:28s} starter_fail={not r0['pass']} solved_pass={r1['pass']}")
            if not r1["pass"]:
                print("  DETAIL:", r1["detail"])
                bad += 1
        finally:
            shutil.rmtree(d1, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
