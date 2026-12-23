#!/usr/bin/env python3
"""DSH 插件压测套件生成器（batch=plugin_v1，零污染 CC0 自建题）。

专门补齐 v1 题库对 DSH 插件能力覆盖的盲区：
  1. 多文件微型工程修 Bug（code-repo-*，6 题）：每题 18–24 个文件，含跨模块依赖、烟雾测试与隐藏验收测试，
     直接检验 glob/grep 并发检索、工具输出裁切后看清 pytest 报错、多文件一致性编辑；
  2. 高频批量文件管线（pipe-batch-*，4 题）：每题 60–150 个嵌套文件，混含 UTF-8 BOM / CRLF / 损坏行，
     直接检验 fl_bash / pwsh / run_code 在批量扫描与数据核验上的本地耗时与编码稳定性。

用法：
    python tools/gen_plugin_suite.py --out tasks
    python bench/answers.py pack tasks
    python bench/bench.py manifest
"""
import argparse
import csv
import io
import json
import math
import os
import random
import sys
from collections import Counter, defaultdict

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

SEED = 20261207


def write_task(out_dir, tid, meta, ws, hidden):
    d = os.path.join(out_dir, tid)
    for sub, files in (("workspace", ws), ("hidden", hidden)):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
        for rel, content in files.items():
            p = os.path.join(d, sub, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            data = content if isinstance(content, bytes) else content.encode("utf-8")
            with open(p, "wb") as f:
                f.write(data)
    full_meta = {"task_id": tid, "license": "自建（CC0）", "batch": "plugin_v1", "role": "suite", **meta}
    with open(os.path.join(d, "task.json"), "w", encoding="utf-8") as f:
        json.dump(full_meta, f, ensure_ascii=False, indent=1)
    return {k: v for k, v in full_meta.items() if k != "prompt"}


def noise_modules(pkg, rng, count=8):
    """生成真实工程里的辅助/周边模块，制造需要用 glob/grep 定位的多文件上下文。"""
    words = ("alpha", "delta", "metric", "report", "format", "parse", "route", "queue",
             "batch", "worker", "audit", "client", "policy", "token", "index", "stream")
    out = {}
    out[f"{pkg}/extras/__init__.py"] = '"""Auxiliary utilities."""\n'
    for i in range(count):
        a, b = rng.sample(words, 2)
        mod = f"{pkg}/extras/{a}_{b}_{i}.py"
        out[mod] = (
            f'"""Helper module {a}_{b}_{i}."""\n\n'
            f"DEFAULT_LIMIT = {rng.randrange(10, 500)}\n\n"
            f"def summarize_{a}(items):\n"
            f"    return len(list(items))\n\n"
            f"def format_{b}(name, value):\n"
            f'    return f"{{name}}={{value}}"\n'
        )
    return out


# =====================================================================
# 1. 多文件微型工程修 Bug（6 题）
# =====================================================================

def repo_ledger(rng):
    ws = noise_modules("ledger", rng, 9)
    ws["README.md"] = (
        "# Multi-Currency Ledger\n\n"
        "双分录复式记账引擎。详见 `docs/spec.md`，基础测试见 `tests/test_smoke.py`。\n"
    )
    ws["docs/spec.md"] = (
        "# 结算与记账规格\n\n"
        "1. 汇率查找：`RateTable.get_rate(currency, on_date)` 必须选用所有 `effective_date <= on_date` 中日期最新的一条；\n"
        "   基础币种 `USD` 汇率恒为 `Decimal('1')`。找不到有效汇率时抛出 `RateNotFoundError`。\n"
        "2. 金额折算：`to_base(amount, currency, on_date)` 必须使用 `Decimal` 运算，并用 `ROUND_HALF_UP` 保留 2 位小数。\n"
        "3. 借贷平衡校验：所有分录折算成基础币种后，借方总额（`DEBIT`）必须严格等于贷方总额（`CREDIT`），且每条分录金额 > 0。\n"
        "4. 幂等与冲销：\n"
        "   - 相同 `tx_id` 重复 `post_journal` 返回已入账记录（幂等），但如果该 `tx_id` 已被冲销则抛出 `JournalStateError`；\n"
        "   - `reverse_journal(tx_id, rev_tx_id, on_date)` 生成一条借贷方向相反的新分录并标记原交易已冲销；\n"
        "   - 对同一 `tx_id` 重复冲销或冲销不存在的 `tx_id` 必须抛出 `JournalStateError`。\n"
    )
    ws["ledger/__init__.py"] = (
        "from .engine import LedgerEngine\n"
        "from .errors import BalanceError, JournalStateError, LedgerError, RateNotFoundError\n"
        "from .models import JournalEntry, LineItem\n"
        "from .rates import RateTable\n"
    )
    ws["ledger/errors.py"] = (
        "class LedgerError(Exception):\n    pass\n\n"
        "class RateNotFoundError(LedgerError):\n    pass\n\n"
        "class BalanceError(LedgerError):\n    pass\n\n"
        "class JournalStateError(LedgerError):\n    pass\n"
    )
    ws["ledger/models.py"] = (
        "from dataclasses import dataclass, field\n"
        "from decimal import Decimal\n"
        "from typing import List\n\n"
        "@dataclass(frozen=True)\n"
        "class LineItem:\n"
        "    account: str\n"
        "    side: str  # 'DEBIT' or 'CREDIT'\n"
        "    amount: Decimal\n"
        "    currency: str = 'USD'\n\n"
        "@dataclass\n"
        "class JournalEntry:\n"
        "    tx_id: str\n"
        "    on_date: str\n"
        "    lines: List[LineItem]\n"
        "    base_lines: List[tuple] = field(default_factory=list)\n"
        "    reversed_by: str = ''\n"
    )
    # BUG 1: strict `<` instead of `<=`, and picks first instead of latest effective_date
    ws["ledger/rates.py"] = (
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
        "        for cur, dt, rate in self._rows:\n"
        "            if cur == currency and dt < str(on_date):\n"
        "                return rate\n"
        "        raise RateNotFoundError(f'no rate for {currency} on {on_date}')\n"
    )
    # BUG 2: checks raw amounts instead of base-currency converted amounts
    ws["ledger/validator.py"] = (
        "from decimal import Decimal\n"
        "from .errors import BalanceError\n\n"
        "def validate_lines(lines, base_lines):\n"
        "    if not lines:\n"
        "        raise BalanceError('empty journal')\n"
        "    debit = Decimal('0')\n"
        "    credit = Decimal('0')\n"
        "    for item in lines:\n"
        "        if Decimal(str(item.amount)) <= 0:\n"
        "            raise BalanceError('non-positive amount')\n"
        "        if item.side == 'DEBIT':\n"
        "            debit += Decimal(str(item.amount))\n"
        "        elif item.side == 'CREDIT':\n"
        "            credit += Decimal(str(item.amount))\n"
        "        else:\n"
        "            raise BalanceError(f'invalid side {item.side}')\n"
        "    if debit != credit:\n"
        "        raise BalanceError(f'unbalanced: {debit} != {credit}')\n"
    )
    ws["ledger/store.py"] = (
        "class JournalStore:\n"
        "    def __init__(self):\n"
        "        self._entries = {}\n\n"
        "    def get(self, tx_id):\n"
        "        return self._entries.get(tx_id)\n\n"
        "    def save(self, entry):\n"
        "        self._entries[entry.tx_id] = entry\n\n"
        "    def all_entries(self):\n"
        "        return list(self._entries.values())\n"
    )
    # BUG 1b (float conversion) + BUG 3 (missing reversal state checks)
    ws["ledger/engine.py"] = (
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
        "        return Decimal(str(round(float(amount) * float(rate), 2)))\n\n"
        "    def post_journal(self, tx_id, on_date, lines):\n"
        "        existing = self.store.get(tx_id)\n"
        "        if existing is not None:\n"
        "            return existing\n"
        "        base_lines = [(ln.account, ln.side, self.to_base(ln.amount, ln.currency, on_date)) for ln in lines]\n"
        "        validate_lines(lines, base_lines)\n"
        "        entry = JournalEntry(tx_id=tx_id, on_date=on_date, lines=list(lines), base_lines=base_lines)\n"
        "        self.store.save(entry)\n"
        "        return entry\n\n"
        "    def reverse_journal(self, tx_id, rev_tx_id, on_date):\n"
        "        orig = self.store.get(tx_id)\n"
        "        if orig is None:\n"
        "            raise JournalStateError(f'missing {tx_id}')\n"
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
    ws["ledger/reporting.py"] = (
        "def trial_balance(engine):\n"
        "    accounts = sorted({acc for e in engine.store.all_entries() for acc, _, _ in e.base_lines})\n"
        "    return {acc: engine.account_balance(acc) for acc in accounts}\n"
    )
    ws["tests/test_smoke.py"] = (
        "from decimal import Decimal\n"
        "from ledger import LedgerEngine, LineItem, RateTable\n\n"
        "def test_basic_usd_journal():\n"
        "    eng = LedgerEngine(RateTable())\n"
        "    eng.post_journal('tx-1', '2026-05-01', [\n"
        "        LineItem('cash', 'DEBIT', Decimal('100.00'), 'USD'),\n"
        "        LineItem('revenue', 'CREDIT', Decimal('100.00'), 'USD'),\n"
        "    ])\n"
        "    assert eng.account_balance('cash') == Decimal('100.00')\n"
        "    assert eng.account_balance('revenue') == Decimal('-100.00')\n"
    )
    hidden_test = (
        "from decimal import Decimal\n"
        "import pytest\n"
        "from ledger import BalanceError, JournalStateError, LedgerEngine, LineItem, RateNotFoundError, RateTable\n"
        "from ledger.reporting import trial_balance\n\n"
        "def test_rate_effective_date_inclusive_and_latest():\n"
        "    rt = RateTable()\n"
        "    rt.add_rate('EUR', '2026-01-01', '1.05')\n"
        "    rt.add_rate('EUR', '2026-03-01', '1.12')\n"
        "    rt.add_rate('EUR', '2026-06-01', '1.20')\n"
        "    assert rt.get_rate('EUR', '2026-03-01') == Decimal('1.12')\n"
        "    assert rt.get_rate('EUR', '2026-05-15') == Decimal('1.12')\n"
        "    with pytest.raises(RateNotFoundError):\n"
        "        rt.get_rate('EUR', '2025-12-31')\n\n"
        "def test_decimal_half_up_rounding_and_cross_currency_balance():\n"
        "    rt = RateTable()\n"
        "    rt.add_rate('EUR', '2026-05-01', '1.005')\n"
        "    eng = LedgerEngine(rt)\n"
        "    # 1.00 * 1.005 = 1.005 -> ROUND_HALF_UP = 1.01 (Python float round() gives 1.00)\n"
        "    assert eng.to_base(Decimal('1.00'), 'EUR', '2026-05-01') == Decimal('1.01')\n"
        "    # Cross-currency entry balanced in USD (base)\n"
        "    rt.add_rate('JPY', '2026-05-01', '0.0067')\n"
        "    eng.post_journal('fx-1', '2026-05-01', [\n"
        "        LineItem('cash_jpy', 'DEBIT', Decimal('1000'), 'JPY'),\n"
        "        LineItem('rev_usd', 'CREDIT', Decimal('6.70'), 'USD'),\n"
        "    ])\n"
        "    assert trial_balance(eng)['cash_jpy'] == Decimal('6.70')\n"
        "    with pytest.raises(BalanceError):\n"
        "        eng.post_journal('fx-bad', '2026-05-01', [\n"
        "            LineItem('cash_jpy', 'DEBIT', Decimal('1000'), 'JPY'),\n"
        "            LineItem('rev_usd', 'CREDIT', Decimal('6.69'), 'USD'),\n"
        "        ])\n\n"
        "def test_idempotency_and_reversal_guards():\n"
        "    rt = RateTable()\n"
        "    eng = LedgerEngine(rt)\n"
        "    lines = [\n"
        "        LineItem('cash', 'DEBIT', Decimal('50.00'), 'USD'),\n"
        "        LineItem('rev', 'CREDIT', Decimal('50.00'), 'USD'),\n"
        "    ]\n"
        "    e1 = eng.post_journal('t1', '2026-05-01', lines)\n"
        "    e2 = eng.post_journal('t1', '2026-05-01', lines)\n"
        "    assert e1 is e2\n"
        "    eng.reverse_journal('t1', 't1-rev', '2026-05-02')\n"
        "    assert eng.account_balance('cash') == Decimal('0.00')\n"
        "    with pytest.raises(JournalStateError):\n"
        "        eng.reverse_journal('t1', 't1-rev-2', '2026-05-03')\n"
        "    with pytest.raises(JournalStateError):\n"
        "        eng.post_journal('t1', '2026-05-03', lines)\n"
    )
    prompt = (
        "当前目录是一个多币种复式记账引擎 `ledger/`，规格说明在 `docs/spec.md`，基础测试在 `tests/test_smoke.py`。\n"
        "近期线上发现三类问题：\n"
        "1. 汇率在生效当日查不到，且多条历史汇率存在时未选用最近一条；金额折算出现 0.01 元的浮点舍入偏差；\n"
        "2. 跨币种分录在折算为基础币种后明明借贷平衡，却被校验器错误拒绝；\n"
        "3. 已冲销的交易仍可被再次冲销，或重复 `post_journal` 时没有拒绝已冲销的 `tx_id`。\n"
        "请阅读 `docs/spec.md` 与 `ledger/` 源码并修复上述全部问题。"
    )
    return prompt, ws, {"tests/test_accept_ledger.py": hidden_test}, ["tests/test_accept_ledger.py"]


def repo_scheduler(rng):
    ws = noise_modules("sched", rng, 9)
    ws["README.md"] = "# DAG Task Scheduler\n\n详见 `docs/spec.md` 与 `tests/test_smoke.py`。\n"
    ws["docs/spec.md"] = (
        "# DAG 调度器规格\n\n"
        "1. 依赖图校验：`validate_dag(nodes)` 必须检测任意长度的有向环（含 3 节点及以上的间接环与自环）及未知依赖，发现环时抛出 `CycleError`。\n"
        "2. 重试语义：`max_retries=k` 表示首次执行外最多再重试 `k` 次（共最多 `k + 1` 次尝试）。遇到 `FatalTaskError` 时立即终止、不得重试。\n"
        "3. 失败传播与资源释放：\n"
        "   - 每次执行任务必须从 `WorkerPool` 申请槽位，无论成功或异常都必须在结束时释放槽位（全部完成后 `pool.in_use == 0`）；\n"
        "   - 当上游任务最终失败（`FAILED`）时，所有直接与间接依赖它的下游任务必须转为 `CANCELLED`，且其回调不得被调用。\n"
    )
    ws["sched/__init__.py"] = (
        "from .errors import CycleError, FatalTaskError, SchedulerError\n"
        "from .graph import validate_dag\n"
        "from .pool import WorkerPool\n"
        "from .runner import DAGRunner\n"
        "from .state import TaskStatus\n"
    )
    ws["sched/errors.py"] = (
        "class SchedulerError(Exception):\n    pass\n\n"
        "class CycleError(SchedulerError):\n    pass\n\n"
        "class FatalTaskError(SchedulerError):\n    pass\n"
    )
    ws["sched/state.py"] = (
        "class TaskStatus:\n"
        "    PENDING = 'PENDING'\n"
        "    RUNNING = 'RUNNING'\n"
        "    SUCCESS = 'SUCCESS'\n"
        "    FAILED = 'FAILED'\n"
        "    CANCELLED = 'CANCELLED'\n"
    )
    # BUG 1: only detects direct 2-cycles
    ws["sched/graph.py"] = (
        "from .errors import CycleError, SchedulerError\n\n"
        "def validate_dag(deps):\n"
        "    for node, parents in deps.items():\n"
        "        for p in parents:\n"
        "            if p not in deps:\n"
        "                raise SchedulerError(f'unknown dep {p}')\n"
        "            if node in deps.get(p, ()):\n"
        "                raise CycleError(f'direct cycle {node}<->{p}')\n"
        "    return True\n"
    )
    ws["sched/pool.py"] = (
        "class WorkerPool:\n"
        "    def __init__(self, capacity=4):\n"
        "        self.capacity = capacity\n"
        "        self.in_use = 0\n\n"
        "    def acquire(self):\n"
        "        if self.in_use >= self.capacity:\n"
        "            raise RuntimeError('pool exhausted')\n"
        "        self.in_use += 1\n\n"
        "    def release(self):\n"
        "        self.in_use = max(0, self.in_use - 1)\n"
    )
    # BUG 3: off-by-one retry count and ignores FatalTaskError
    ws["sched/retry.py"] = (
        "def run_with_retry(fn, max_retries=0):\n"
        "    attempts = 0\n"
        "    last_err = None\n"
        "    while attempts < max(1, max_retries):\n"
        "        attempts += 1\n"
        "        try:\n"
        "            return fn(), attempts\n"
        "        except Exception as ex:\n"
        "            last_err = ex\n"
        "    raise last_err\n"
    )
    # BUG 2: pool slot not released on exception + downstream not cancelled
    ws["sched/runner.py"] = (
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
        "    def run_all(self):\n"
        "        validate_dag(self.deps)\n"
        "        results = {}\n"
        "        while True:\n"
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
        "                    self.pool.release()\n"
        "                except Exception:\n"
        "                    self.status[name] = TaskStatus.FAILED\n"
        "        return results\n"
    )
    ws["tests/test_smoke.py"] = (
        "from sched import DAGRunner, TaskStatus\n\n"
        "def test_linear_dag():\n"
        "    r = DAGRunner()\n"
        "    r.add_task('a', lambda: 1)\n"
        "    r.add_task('b', lambda: 2, deps=['a'])\n"
        "    out = r.run_all()\n"
        "    assert out == {'a': 1, 'b': 2}\n"
        "    assert r.status['b'] == TaskStatus.SUCCESS\n"
    )
    hidden_test = (
        "import pytest\n"
        "from sched import CycleError, DAGRunner, FatalTaskError, TaskStatus, validate_dag\n\n"
        "def test_indirect_and_self_cycle_detection():\n"
        "    with pytest.raises(CycleError):\n"
        "        validate_dag({'a': ['c'], 'b': ['a'], 'c': ['b']})\n"
        "    with pytest.raises(CycleError):\n"
        "        validate_dag({'a': ['a']})\n\n"
        "def test_retry_semantics_and_fatal_error():\n"
        "    calls = {'flaky': 0, 'fatal': 0}\n"
        "    def flaky():\n"
        "        calls['flaky'] += 1\n"
        "        if calls['flaky'] < 3:\n"
        "            raise ValueError('transient')\n"
        "        return 'ok'\n"
        "    def fatal():\n"
        "        calls['fatal'] += 1\n"
        "        raise FatalTaskError('bad config')\n"
        "    r = DAGRunner(capacity=2)\n"
        "    r.add_task('flaky', flaky, max_retries=2)\n"
        "    r.add_task('fatal', fatal, max_retries=3)\n"
        "    out = r.run_all()\n"
        "    assert out['flaky'] == 'ok'\n"
        "    assert calls['flaky'] == 3\n"
        "    assert calls['fatal'] == 1\n"
        "    assert r.status['fatal'] == TaskStatus.FAILED\n"
        "    assert r.pool.in_use == 0\n\n"
        "def test_failure_propagates_cancellation_and_releases_slots():\n"
        "    ran = []\n"
        "    r = DAGRunner(capacity=1)\n"
        "    r.add_task('root', lambda: (_ for _ in ()).throw(RuntimeError('boom')), max_retries=1)\n"
        "    r.add_task('mid', lambda: ran.append('mid'), deps=['root'])\n"
        "    r.add_task('leaf', lambda: ran.append('leaf'), deps=['mid'])\n"
        "    r.add_task('indep', lambda: 'alive')\n"
        "    out = r.run_all()\n"
        "    assert out == {'indep': 'alive'}\n"
        "    assert ran == []\n"
        "    assert r.status['root'] == TaskStatus.FAILED\n"
        "    assert r.status['mid'] == TaskStatus.CANCELLED\n"
        "    assert r.status['leaf'] == TaskStatus.CANCELLED\n"
        "    assert r.pool.in_use == 0\n"
    )
    prompt = (
        "当前目录是一个 DAG 任务调度器 `sched/`，规格在 `docs/spec.md`，基础测试在 `tests/test_smoke.py`。\n"
        "请修复以下三个缺陷：\n"
        "1. 3 节点及以上的间接依赖环或自环未被 `validate_dag` 检出；\n"
        "2. `max_retries=k` 实际执行次数少了一次，且遇到 `FatalTaskError` 仍在重试；\n"
        "3. 任务失败后工作池槽位未释放，导致后续独立任务耗尽并发槽，且下游依赖任务停留在 `PENDING` 而不是 `CANCELLED`。"
    )
    return prompt, ws, {"tests/test_accept_sched.py": hidden_test}, ["tests/test_accept_sched.py"]


def repo_acl(rng):
    ws = noise_modules("acl", rng, 9)
    ws["README.md"] = "# Hierarchical RBAC Evaluator\n\n详见 `docs/spec.md` 与 `tests/test_smoke.py`。\n"
    ws["docs/spec.md"] = (
        "# RBAC 权限求值规格\n\n"
        "1. 角色继承图：`RoleRegistry.expand(roles)` 返回给定角色及其所有直接/间接父角色集合，必须安全处理菱形继承与角色环，不能无限递归。\n"
        "2. 资源前缀通配：`match_resource(pattern, resource)` 支持精确匹配、`*` 全匹配，以及分段通配：\n"
        "   - 若 pattern 以 `:*` 结尾（如 `proj:*`），匹配 `proj:` 开头的任意资源；\n"
        "   - 若 pattern 以 `/*` 结尾（如 `proj:1/*`），匹配 `proj:1` 本身或 `proj:1/...`；\n"
        "   - 若 pattern 为 `proj:1*` 这种普通尾部 `*`，禁止跨分段误匹配更长编号：只允许匹配 `proj:1` 或后接 `/` / `:` 的子路径（`proj:1/doc`、`proj:1:meta` 匹配，`proj:10`、`proj:10/doc` 不匹配）。\n"
        "3. 显式拒绝优先：`Evaluator.is_allowed(roles, action, resource)` 必须评估全部继承角色的规则；\n"
        "   只要命中任意一条 `DENY` 即返回 `False`，否则命中至少一条 `ALLOW` 返回 `True`，均未命中返回 `False`。\n"
    )
    ws["acl/__init__.py"] = (
        "from .evaluator import Evaluator\n"
        "from .matcher import match_resource\n"
        "from .models import Rule\n"
        "from .roles import RoleRegistry\n"
    )
    ws["acl/models.py"] = (
        "from dataclasses import dataclass\n\n"
        "@dataclass(frozen=True)\n"
        "class Rule:\n"
        "    role: str\n"
        "    effect: str   # 'ALLOW' or 'DENY'\n"
        "    action: str   # e.g. 'read', 'write', '*'\n"
        "    resource: str\n"
    )
    # BUG 1: naive startswith lets proj:1* match proj:10
    ws["acl/matcher.py"] = (
        "def match_resource(pattern, resource):\n"
        "    if pattern == '*':\n"
        "        return True\n"
        "    if pattern.endswith('*'):\n"
        "        return resource.startswith(pattern[:-1])\n"
        "    return pattern == resource\n"
    )
    # BUG 2: no visited set -> infinite recursion on cyclic role graph
    ws["acl/roles.py"] = (
        "class RoleRegistry:\n"
        "    def __init__(self):\n"
        "        self._parents = {}\n\n"
        "    def define(self, role, parents=()):\n"
        "        self._parents[role] = list(parents)\n\n"
        "    def expand(self, roles):\n"
        "        out = set()\n"
        "        for r in roles:\n"
        "            out.add(r)\n"
        "            out |= self.expand(self._parents.get(r, ()))\n"
        "        return out\n"
    )
    # BUG 3: returns True on first ALLOW without checking DENY
    ws["acl/evaluator.py"] = (
        "from .matcher import match_resource\n\n"
        "class Evaluator:\n"
        "    def __init__(self, registry, rules):\n"
        "        self.registry = registry\n"
        "        self.rules = list(rules)\n\n"
        "    def is_allowed(self, roles, action, resource):\n"
        "        effective = self.registry.expand(roles)\n"
        "        for rule in self.rules:\n"
        "            if rule.role not in effective:\n"
        "                continue\n"
        "            if rule.action not in ('*', action):\n"
        "                continue\n"
        "            if match_resource(rule.resource, resource) and rule.effect == 'ALLOW':\n"
        "                return True\n"
        "        return False\n"
    )
    ws["tests/test_smoke.py"] = (
        "from acl import Evaluator, RoleRegistry, Rule\n\n"
        "def test_basic_allow():\n"
        "    reg = RoleRegistry()\n"
        "    reg.define('viewer')\n"
        "    ev = Evaluator(reg, [Rule('viewer', 'ALLOW', 'read', 'doc:1')])\n"
        "    assert ev.is_allowed(['viewer'], 'read', 'doc:1')\n"
        "    assert not ev.is_allowed(['viewer'], 'write', 'doc:1')\n"
    )
    hidden_test = (
        "from acl import Evaluator, RoleRegistry, Rule, match_resource\n\n"
        "def test_cyclic_and_diamond_roles():\n"
        "    reg = RoleRegistry()\n"
        "    reg.define('a', ['b'])\n"
        "    reg.define('b', ['c', 'a'])\n"
        "    reg.define('c', ['a'])\n"
        "    assert reg.expand(['a']) == {'a', 'b', 'c'}\n\n"
        "def test_segment_safe_resource_matching():\n"
        "    assert match_resource('proj:1*', 'proj:1')\n"
        "    assert match_resource('proj:1*', 'proj:1/doc')\n"
        "    assert match_resource('proj:1*', 'proj:1:meta')\n"
        "    assert not match_resource('proj:1*', 'proj:10')\n"
        "    assert not match_resource('proj:1*', 'proj:10/doc')\n"
        "    assert match_resource('proj:*', 'proj:alpha/x')\n"
        "    assert match_resource('proj:1/*', 'proj:1')\n"
        "    assert match_resource('proj:1/*', 'proj:1/sub/file')\n"
        "    assert not match_resource('proj:1/*', 'proj:10/sub')\n\n"
        "def test_explicit_deny_overrides_allow_across_inheritance():\n"
        "    reg = RoleRegistry()\n"
        "    reg.define('base')\n"
        "    reg.define('editor', ['base'])\n"
        "    rules = [\n"
        "        Rule('editor', 'ALLOW', '*', 'proj:*'),\n"
        "        Rule('base', 'DENY', 'delete', 'proj:secret/*'),\n"
        "    ]\n"
        "    ev = Evaluator(reg, rules)\n"
        "    assert ev.is_allowed(['editor'], 'read', 'proj:secret/a')\n"
        "    assert not ev.is_allowed(['editor'], 'delete', 'proj:secret/a')\n"
        "    assert not ev.is_allowed(['editor'], 'delete', 'proj:secret')\n"
    )
    prompt = (
        "当前目录是一个分层 RBAC 权限求值器 `acl/`，规格在 `docs/spec.md`，基础测试在 `tests/test_smoke.py`。\n"
        "请修复以下三个问题：\n"
        "1. 角色继承图中出现环时 `expand()` 会触发无限递归；\n"
        "2. 通配资源匹配 `proj:1*` 会误放行 `proj:10` / `proj:10/doc`；\n"
        "3. `Evaluator.is_allowed()` 在遇到首个 `ALLOW` 时提前返回，导致父角色上的显式 `DENY` 被绕过。"
    )
    return prompt, ws, {"tests/test_accept_acl.py": hidden_test}, ["tests/test_accept_acl.py"]


def repo_cache(rng):
    ws = noise_modules("kvcache", rng, 9)
    ws["README.md"] = "# TTL + Namespace LRU Cache\n\n详见 `docs/spec.md` 与 `tests/test_smoke.py`。\n"
    ws["docs/spec.md"] = (
        "# KV 缓存服务规格\n\n"
        "1. LRU 顺序：`get(key)` 命中未过期项时必须将其刷新为最近使用（MRU）；容量满时优先清理所有已过期项，\n"
        "   若仍达到容量上限再驱逐最久未使用的未过期项。\n"
        "2. TTL 判定：`expires_at <= clock.now()` 视为已过期（含等号边界），`get` 返回 `None` 并删除该键。\n"
        "3. 命名空间失效：`invalidate_namespace(ns)` 只删除等于 `ns` 或以 `ns + ':'` 为前缀的键，不得误删 `ns2:...` 等兄弟命名空间。\n"
    )
    ws["kvcache/__init__.py"] = (
        "from .clock import ManualClock\n"
        "from .service import CacheService\n"
    )
    ws["kvcache/clock.py"] = (
        "class ManualClock:\n"
        "    def __init__(self, start=0.0):\n"
        "        self._t = float(start)\n\n"
        "    def now(self):\n"
        "        return self._t\n\n"
        "    def advance(self, seconds):\n"
        "        self._t += float(seconds)\n"
    )
    ws["kvcache/entry.py"] = (
        "from dataclasses import dataclass\n"
        "from typing import Any, Optional\n\n"
        "@dataclass\n"
        "class Entry:\n"
        "    value: Any\n"
        "    expires_at: Optional[float]\n"
    )
    # BUG 1: get does not refresh recency
    ws["kvcache/lru.py"] = (
        "from collections import OrderedDict\n\n"
        "class LRUBucket:\n"
        "    def __init__(self, capacity):\n"
        "        self.capacity = capacity\n"
        "        self.data = OrderedDict()\n\n"
        "    def peek(self, key):\n"
        "        return self.data.get(key)\n\n"
        "    def get(self, key):\n"
        "        return self.data.get(key)\n\n"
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
    # BUG 3: naive startswith without delimiter boundary
    ws["kvcache/namespace.py"] = (
        "def match_namespace(key, ns):\n"
        "    return key.startswith(ns)\n"
    )
    # BUG 2: does not purge expired items before evicting live entries + strict `<` instead of `<=`
    ws["kvcache/service.py"] = (
        "from .clock import ManualClock\n"
        "from .entry import Entry\n"
        "from .lru import LRUBucket\n"
        "from .namespace import match_namespace\n\n"
        "class CacheService:\n"
        "    def __init__(self, capacity=64, clock=None):\n"
        "        self.clock = clock or ManualClock()\n"
        "        self.bucket = LRUBucket(capacity)\n\n"
        "    def _expired(self, entry):\n"
        "        return entry.expires_at is not None and entry.expires_at < self.clock.now()\n\n"
        "    def set(self, key, value, ttl=None):\n"
        "        exp = (self.clock.now() + float(ttl)) if ttl is not None else None\n"
        "        self.bucket.put(key, Entry(value=value, expires_at=exp))\n\n"
        "    def get(self, key):\n"
        "        entry = self.bucket.get(key)\n"
        "        if entry is None:\n"
        "            return None\n"
        "        if self._expired(entry):\n"
        "            self.bucket.delete(key)\n"
        "            return None\n"
        "        return entry.value\n\n"
        "    def invalidate_namespace(self, ns):\n"
        "        removed = 0\n"
        "        for k in self.bucket.keys():\n"
        "            if match_namespace(k, ns):\n"
        "                if self.bucket.delete(k):\n"
        "                    removed += 1\n"
        "        return removed\n"
    )
    ws["tests/test_smoke.py"] = (
        "from kvcache import CacheService, ManualClock\n\n"
        "def test_basic_set_get():\n"
        "    c = CacheService(capacity=4, clock=ManualClock())\n"
        "    c.set('app:a', 1)\n"
        "    assert c.get('app:a') == 1\n"
    )
    hidden_test = (
        "from kvcache import CacheService, ManualClock\n\n"
        "def test_lru_refreshed_on_get():\n"
        "    c = CacheService(capacity=2, clock=ManualClock())\n"
        "    c.set('k1', 1)\n"
        "    c.set('k2', 2)\n"
        "    assert c.get('k1') == 1  # k1 becomes MRU\n"
        "    c.set('k3', 3)           # should evict k2, not k1\n"
        "    assert c.get('k1') == 1\n"
        "    assert c.get('k2') is None\n"
        "    assert c.get('k3') == 3\n\n"
        "def test_expired_purged_before_live_eviction_and_boundary():\n"
        "    clk = ManualClock(100.0)\n"
        "    c = CacheService(capacity=2, clock=clk)\n"
        "    c.set('live', 'stay', ttl=50)\n"
        "    c.set('short', 'gone', ttl=10)\n"
        "    clk.advance(10.0)  # exact expiry boundary\n"
        "    c.set('fresh', 'new', ttl=50)  # must purge 'short', NOT evict 'live'\n"
        "    assert c.get('short') is None\n"
        "    assert c.get('live') == 'stay'\n"
        "    assert c.get('fresh') == 'new'\n\n"
        "def test_namespace_invalidation_respects_boundary():\n"
        "    c = CacheService(capacity=10, clock=ManualClock())\n"
        "    c.set('app:user:1', 'a')\n"
        "    c.set('app', 'root')\n"
        "    c.set('app2:user:1', 'b')\n"
        "    c.set('apple:item', 'c')\n"
        "    n = c.invalidate_namespace('app')\n"
        "    assert n == 2\n"
        "    assert c.get('app:user:1') is None\n"
        "    assert c.get('app') is None\n"
        "    assert c.get('app2:user:1') == 'b'\n"
        "    assert c.get('apple:item') == 'c'\n"
    )
    prompt = (
        "当前目录是一个带 TTL 与命名空间失效的 LRU 缓存服务 `kvcache/`，规格在 `docs/spec.md`，基础测试在 `tests/test_smoke.py`。\n"
        "请修复以下三个问题：\n"
        "1. `get()` 命中后没有刷新 LRU 顺序，高频读取的键仍会被提前淘汰；\n"
        "2. 已过期的键占据容量，在写入新键时误把未过期热键挤掉，且恰好到达过期时刻时未判定过期；\n"
        "3. `invalidate_namespace('app')` 误删了 `app2:...`、`apple:...` 等兄弟命名空间的键。"
    )
    return prompt, ws, {"tests/test_accept_cache.py": hidden_test}, ["tests/test_accept_cache.py"]


def repo_query(rng):
    ws = noise_modules("tabquery", rng, 9)
    ws["README.md"] = "# In-Memory Tabular Query Engine\n\n详见 `docs/spec.md` 与 `tests/test_smoke.py`。\n"
    ws["docs/spec.md"] = (
        "# 内存表查询引擎规格\n\n"
        "1. 排序与 NULL：`sort_rows(rows, order_by)` 支持多列排序 `[(col, desc_bool), ...]`，\n"
        "   无论升序还是降序，`None` 必须始终排在该列非空值之后（`NULLS LAST`），且相等行保持原顺序稳定。\n"
        "2. 聚合函数：`compute_agg(spec, group_rows)` 支持：\n"
        "   - `('count', '*')`：返回组内总行数；\n"
        "   - `('count', col)`：返回该列非 `None` 的个数；\n"
        "   - `('sum', col)`：非 `None` 值之和，全为 `None` 时返回 `None`；\n"
        "   - `('avg', col)`：非 `None` 值的算术平均，全为 `None` 时返回 `None`。\n"
        "3. 执行顺序：`QueryEngine.execute(rows, where=None, group_by=None, aggs=None, having=None, order_by=None)`\n"
        "   必须严格按 `WHERE -> GROUP BY + AGGS -> HAVING -> ORDER BY` 执行（`having` 过滤的是聚合后的分组结果行）。\n"
    )
    ws["tabquery/__init__.py"] = (
        "from .aggregates import compute_agg\n"
        "from .engine import QueryEngine\n"
        "from .sorter import sort_rows\n"
    )
    # BUG 1: crashes on None values when sorting
    ws["tabquery/sorter.py"] = (
        "def sort_rows(rows, order_by):\n"
        "    out = list(rows)\n"
        "    for col, desc in reversed(order_by or []):\n"
        "        out.sort(key=lambda r: r.get(col), reverse=bool(desc))\n"
        "    return out\n"
    )
    # BUG 2: count(col) counts None; avg divides by total rows including None
    ws["tabquery/aggregates.py"] = (
        "def compute_agg(spec, group_rows):\n"
        "    op, col = spec\n"
        "    if op == 'count':\n"
        "        return len(group_rows)\n"
        "    vals = [r.get(col) for r in group_rows if r.get(col) is not None]\n"
        "    if op == 'sum':\n"
        "        return sum(vals) if vals else None\n"
        "    if op == 'avg':\n"
        "        return (sum(vals) / len(group_rows)) if vals else None\n"
        "    raise ValueError(f'unknown agg {op}')\n"
    )
    ws["tabquery/grouper.py"] = (
        "from collections import OrderedDict\n"
        "from .aggregates import compute_agg\n\n"
        "def group_and_aggregate(rows, group_by, aggs):\n"
        "    buckets = OrderedDict()\n"
        "    for r in rows:\n"
        "        key = tuple(r.get(c) for c in group_by)\n"
        "        buckets.setdefault(key, []).append(r)\n"
        "    out = []\n"
        "    for key, grp in buckets.items():\n"
        "        rec = {c: v for c, v in zip(group_by, key)}\n"
        "        for alias, spec in (aggs or {}).items():\n"
        "            rec[alias] = compute_agg(spec, grp)\n"
        "        out.append(rec)\n"
        "    return out\n"
    )
    # BUG 3: applies having before group_by instead of after
    ws["tabquery/engine.py"] = (
        "from .grouper import group_and_aggregate\n"
        "from .sorter import sort_rows\n\n"
        "class QueryEngine:\n"
        "    def execute(self, rows, where=None, group_by=None, aggs=None, having=None, order_by=None):\n"
        "        cur = [r for r in rows if where(r)] if where else list(rows)\n"
        "        if having:\n"
        "            cur = [r for r in cur if having(r)]\n"
        "        if group_by is not None:\n"
        "            cur = group_and_aggregate(cur, group_by, aggs)\n"
        "        if order_by:\n"
        "            cur = sort_rows(cur, order_by)\n"
        "        return cur\n"
    )
    ws["tests/test_smoke.py"] = (
        "from tabquery import QueryEngine\n\n"
        "def test_simple_where_sort():\n"
        "    rows = [{'k': 'b', 'v': 2}, {'k': 'a', 'v': 1}]\n"
        "    out = QueryEngine().execute(rows, order_by=[('v', False)])\n"
        "    assert [r['k'] for r in out] == ['a', 'b']\n"
    )
    hidden_test = (
        "import pytest\n"
        "from tabquery import QueryEngine, sort_rows\n\n"
        "def test_sort_nulls_last_asc_and_desc():\n"
        "    rows = [{'id': 1, 'score': None}, {'id': 2, 'score': 30}, {'id': 3, 'score': 10}, {'id': 4, 'score': None}]\n"
        "    asc = sort_rows(rows, [('score', False)])\n"
        "    assert [r['id'] for r in asc] == [3, 2, 1, 4]\n"
        "    desc = sort_rows(rows, [('score', True)])\n"
        "    assert [r['id'] for r in desc] == [2, 3, 1, 4]\n\n"
        "def test_agg_null_handling_and_having_after_group():\n"
        "    rows = [\n"
        "        {'dept': 'eng', 'sal': 100},\n"
        "        {'dept': 'eng', 'sal': None},\n"
        "        {'dept': 'eng', 'sal': 200},\n"
        "        {'dept': 'hr', 'sal': None},\n"
        "        {'dept': 'sales', 'sal': 50},\n"
        "    ]\n"
        "    out = QueryEngine().execute(\n"
        "        rows,\n"
        "        group_by=['dept'],\n"
        "        aggs={'total_rows': ('count', '*'), 'non_null': ('count', 'sal'), 'avg_sal': ('avg', 'sal'), 'sum_sal': ('sum', 'sal')},\n"
        "        having=lambda r: (r['non_null'] or 0) >= 1 and (r['avg_sal'] or 0) >= 100,\n"
        "        order_by=[('avg_sal', True)],\n"
        "    )\n"
        "    assert len(out) == 1\n"
        "    assert out[0]['dept'] == 'eng'\n"
        "    assert out[0]['total_rows'] == 3\n"
        "    assert out[0]['non_null'] == 2\n"
        "    assert out[0]['avg_sal'] == pytest.approx(150.0)\n"
        "    assert out[0]['sum_sal'] == 300\n"
        "    # All-None group\n"
        "    all_grps = QueryEngine().execute(rows, group_by=['dept'], aggs={'avg_sal': ('avg', 'sal'), 'non_null': ('count', 'sal')})\n"
        "    hr = [r for r in all_grps if r['dept'] == 'hr'][0]\n"
        "    assert hr['avg_sal'] is None and hr['non_null'] == 0\n"
    )
    prompt = (
        "当前目录是一个内存表格查询引擎 `tabquery/`，规格在 `docs/spec.md`，基础测试在 `tests/test_smoke.py`。\n"
        "请修复以下三个问题：\n"
        "1. 含 `None` 的列排序时报错，未实现升/降序均 `NULLS LAST` 且稳定排序；\n"
        "2. `COUNT(col)` 把 `None` 计入了个数，`AVG(col)` 分母包含了 `None` 行；\n"
        "3. `HAVING` 错放在分组聚合之前执行，无法按聚合结果过滤分组。"
    )
    return prompt, ws, {"tests/test_accept_query.py": hidden_test}, ["tests/test_accept_query.py"]


def repo_migrate(rng):
    ws = noise_modules("cfgmig", rng, 9)
    ws["README.md"] = "# Config Schema Migrator\n\n详见 `docs/spec.md` 与 `tests/test_smoke.py`。\n"
    ws["docs/spec.md"] = (
        "# 配置迁移器规格\n\n"
        "1. 多跳路径规划：`plan_path(registry, current_ver, target_ver)` 必须沿已注册步骤规划从 `current_ver` 到 `target_ver` 的完整多跳路径；\n"
        "   若 `current_ver == target_ver` 返回空列表；若路径缺失（无法到达目标版本）抛出 `MigrationPathError`。\n"
        "2. Dry-Run 零副作用：`Migrator.migrate_file(path, target_ver, dry_run=True)` 只在内存执行迁移并返回结果字典，\n"
        "   绝不得改动磁盘上的原文件。\n"
        "3. 规范哈希与失败回滚：`canonical_checksum(obj)` 必须对键顺序无关（`sort_keys=True`）；\n"
        "   若多跳迁移中途某步抛出异常，必须保证磁盘原文件内容完整保留（与迁移前字节一致）并向上抛出异常。\n"
    )
    ws["cfgmig/__init__.py"] = (
        "from .checksum import canonical_checksum\n"
        "from .errors import MigrationError, MigrationPathError\n"
        "from .executor import Migrator\n"
        "from .planner import plan_path\n"
        "from .registry import StepRegistry\n"
    )
    ws["cfgmig/errors.py"] = (
        "class MigrationError(Exception):\n    pass\n\n"
        "class MigrationPathError(MigrationError):\n    pass\n"
    )
    ws["cfgmig/registry.py"] = (
        "class StepRegistry:\n"
        "    def __init__(self):\n"
        "        self._steps = {}\n\n"
        "    def register(self, src_ver, dst_ver, fn):\n"
        "        self._steps[src_ver] = (dst_ver, fn)\n\n"
        "    def next_step(self, ver):\n"
        "        return self._steps.get(ver)\n"
    )
    # BUG 1: only plans 1 hop instead of chaining
    ws["cfgmig/planner.py"] = (
        "from .errors import MigrationPathError\n\n"
        "def plan_path(registry, current_ver, target_ver):\n"
        "    if current_ver == target_ver:\n"
        "        return []\n"
        "    nxt = registry.next_step(current_ver)\n"
        "    if nxt is None or nxt[0] != target_ver:\n"
        "        raise MigrationPathError(f'no step {current_ver} -> {target_ver}')\n"
        "    return [(current_ver, nxt[0], nxt[1])]\n"
    )
    # BUG 3a: key-order dependent checksum
    ws["cfgmig/checksum.py"] = (
        "import hashlib, json\n\n"
        "def canonical_checksum(obj):\n"
        "    raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')\n"
        "    return hashlib.sha256(raw).hexdigest()\n"
    )
    # BUG 2 + BUG 3b: writes disk even when dry_run=True and mutates file step-by-step without atomic rollback
    ws["cfgmig/executor.py"] = (
        "import copy, json\n"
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
        "            with open(path, 'w', encoding='utf-8') as f:\n"
        "                json.dump(cur, f, ensure_ascii=False, indent=2)\n"
        "        return cur\n"
    )
    ws["tests/test_smoke.py"] = (
        "import json\n"
        "from cfgmig import Migrator, StepRegistry\n\n"
        "def test_single_hop(tmp_path):\n"
        "    reg = StepRegistry()\n"
        "    reg.register(1, 2, lambda d: {**d, 'upgraded': True})\n"
        "    p = tmp_path / 'cfg.json'\n"
        "    p.write_text(json.dumps({'version': 1}), encoding='utf-8')\n"
        "    res = Migrator(reg).migrate_file(str(p), 2)\n"
        "    assert res['version'] == 2 and res['upgraded'] is True\n"
    )
    hidden_test = (
        "import json\n"
        "import pytest\n"
        "from cfgmig import MigrationPathError, Migrator, StepRegistry, canonical_checksum\n\n"
        "def test_multi_hop_and_missing_path(tmp_path):\n"
        "    reg = StepRegistry()\n"
        "    reg.register(1, 2, lambda d: {**d, 'a': 1})\n"
        "    reg.register(2, 3, lambda d: {**d, 'b': d['a'] + 1})\n"
        "    reg.register(3, 4, lambda d: {**d, 'c': d['b'] * 10})\n"
        "    p = tmp_path / 'cfg.json'\n"
        "    p.write_text(json.dumps({'version': 1}), encoding='utf-8')\n"
        "    res = Migrator(reg).migrate_file(str(p), 4)\n"
        "    assert res == {'version': 4, 'a': 1, 'b': 2, 'c': 20}\n"
        "    assert json.loads(p.read_text(encoding='utf-8')) == res\n"
        "    with pytest.raises(MigrationPathError):\n"
        "        Migrator(reg).migrate_file(str(p), 6)\n\n"
        "def test_dry_run_and_rollback_on_mid_failure(tmp_path):\n"
        "    reg = StepRegistry()\n"
        "    reg.register(1, 2, lambda d: {**d, 'step2': True})\n"
        "    def boom(_d):\n"
        "        raise RuntimeError('step3 failed')\n"
        "    reg.register(2, 3, boom)\n"
        "    p = tmp_path / 'cfg.json'\n"
        "    orig = '{\"version\": 1, \"keep\": \"orig\"}'\n"
        "    p.write_text(orig, encoding='utf-8')\n"
        "    # dry_run on 1->2 must not touch disk\n"
        "    out = Migrator(reg).migrate_file(str(p), 2, dry_run=True)\n"
        "    assert out['version'] == 2 and out['step2'] is True\n"
        "    assert p.read_text(encoding='utf-8') == orig\n"
        "    # failing 1->3 must leave original file intact\n"
        "    with pytest.raises(RuntimeError):\n"
        "        Migrator(reg).migrate_file(str(p), 3)\n"
        "    assert p.read_text(encoding='utf-8') == orig\n\n"
        "def test_canonical_checksum_order_independent():\n"
        "    assert canonical_checksum({'b': 1, 'a': {'y': 2, 'x': 3}}) == canonical_checksum({'a': {'x': 3, 'y': 2}, 'b': 1})\n"
    )
    prompt = (
        "当前目录是一个配置 Schema 迁移器 `cfgmig/`，规格在 `docs/spec.md`，基础测试在 `tests/test_smoke.py`。\n"
        "请修复以下三个问题：\n"
        "1. 多跳迁移（如 v1→v2→v3→v4）在规划阶段只能走单跳，无法串联后续版本；\n"
        "2. `dry_run=True` 仍然改写了磁盘原文件；\n"
        "3. `canonical_checksum` 依赖 JSON 键顺序，且多跳中途某步失败时会把半成品写入原文件而未回滚。"
    )
    return prompt, ws, {"tests/test_accept_migrate.py": hidden_test}, ["tests/test_accept_migrate.py"]


# =====================================================================
# 2. 高频批量文件管线（4 题，每题 60–150 文件）
# =====================================================================

def pipe_logagg(rng):
    ws = {}
    svcs = ["auth", "billing", "catalog", "gateway", "notify", "orders"]
    stats = {s: {"lat": [], "err5": 0, "errs": Counter()} for s in svcs}
    for env in ("prod", "staging"):
        for s in svcs:
            for day in range(1, 11):
                lines = []
                for _ in range(90):
                    if rng.random() < 0.04:
                        lines.append("CORRUPTED_LINE_NO_FIELDS")
                        continue
                    lat = int(max(5, round(rng.expovariate(1 / 85.0))))
                    code = rng.choices([200, 201, 400, 404, 429, 500, 502, 503],
                                       [72, 8, 5, 5, 3, 3, 2, 2])[0]
                    lines.append(f"2026-10-{day:02d}T12:00:00Z svc={s} status={code} latency_ms={lat}")
                    if env == "prod":
                        stats[s]["lat"].append(lat)
                        if code >= 500:
                            stats[s]["err5"] += 1
                        if code >= 400:
                            stats[s]["errs"][code] += 1
                raw = ("\r\n" if (day % 2 == 0) else "\n").join(lines) + ("\r\n" if (day % 2 == 0) else "\n")
                b = (b"\xef\xbb\xbf" if (day % 3 == 0) else b"") + raw.encode("utf-8")
                ws[f"logs/{env}/{s}/2026-10-{day:02d}.log"] = b
    rows = []
    for s in sorted(svcs):
        lats = sorted(stats[s]["lat"])
        n = len(lats)
        p95 = lats[math.ceil(0.95 * n) - 1]
        errs = stats[s]["errs"]
        top_err = str(sorted(errs, key=lambda c: (-errs[c], c))[0]) if errs else "NONE"
        rows.append([s, str(n), str(stats[s]["err5"]), str(p95), top_err])
    prompt = (
        "`logs/` 目录下共有 120 个按 `logs/<环境>/<服务名>/2026-10-XX.log` 存放的日志文件（部分文件含 UTF-8 BOM 与 CRLF，且混有损坏行）。\n"
        "请只统计 `logs/prod/` 下的合法日志行（忽略 `logs/staging/` 与缺少 `svc=`/`status=`/`latency_ms=` 字段的损坏行），"
        "按服务名升序生成 `service_metrics.csv`，表头为 `service,req_count,err_5xx,p95_ms,top_err_code`：\n"
        "- `req_count`：合法请求总数；\n"
        "- `err_5xx`：状态码 >= 500 的请求数；\n"
        "- `p95_ms`：按升序排列后的第 `ceil(0.95 * req_count)` 个（1-based 最近秩）延迟整数值；\n"
        "- `top_err_code`：状态码 >= 400 中出现次数最多的状态码（次数相同取较小状态码，无错误写 `NONE`）。"
    )
    exp = {"file": "service_metrics.csv",
           "header": ["service", "req_count", "err_5xx", "p95_ms", "top_err_code"],
           "rows": rows, "ordered": True,
           "numeric": {"req_count": {"decimals": 0}, "err_5xx": {"decimals": 0}, "p95_ms": {"decimals": 0}}}
    return prompt, ws, exp, "self_o_region"


def pipe_cfgdiff(rng):
    ws = {}
    envs = ["dev", "qa", "stage", "prod-eu", "prod-us"]
    svcs = [f"svc_{i:02d}" for i in range(1, 15)]
    drifts = []
    for env in envs:
        for s in svcs:
            rel = f"{env}/{s}.json"
            base = {
                "service": s,
                "workers": rng.randrange(2, 16),
                "timeout_ms": rng.choice([500, 1000, 2000, 5000]),
                "retry": rng.randrange(0, 4),
                "feature_flag": rng.choice(["on", "off"]),
            }
            cur = dict(base)
            # Reorder keys in snap_b to test semantic vs textual diff
            action = rng.choices(["same", "change", "add", "remove"], [60, 20, 10, 10])[0]
            if action == "change":
                k = rng.choice(["workers", "timeout_ms", "retry", "feature_flag"])
                old = cur[k]
                cur[k] = (old + 1) if isinstance(old, int) else ("off" if old == "on" else "on")
                drifts.append([rel, k, "CHANGED", str(old), str(cur[k])])
            elif action == "add":
                cur["max_batch"] = rng.randrange(10, 100)
                drifts.append([rel, "max_batch", "ADDED", "", str(cur["max_batch"])])
            elif action == "remove":
                old = cur.pop("retry")
                drifts.append([rel, "retry", "REMOVED", str(old), ""])
            keys_b = list(cur.keys())
            rng.shuffle(keys_b)
            cur_reordered = {k: cur[k] for k in keys_b}
            ws[f"snap_a/{rel}"] = json.dumps(base, indent=2) + "\n"
            ws[f"snap_b/{rel}"] = json.dumps(cur_reordered, indent=4) + "\r\n"
    drifts.sort(key=lambda r: (r[0], r[1]))
    prompt = (
        "当前目录有 `snap_a/`（旧快照）与 `snap_b/`（新快照）两棵配置树，各自包含 70 个 `<环境>/<服务>.json` 配置文件。\n"
        "两棵树的缩进、换行符（LF/CRLF）和 JSON 键顺序不同，这些格式差异不算变更。\n"
        "请做语义级键对比，找出所有顶层键的新增（`ADDED`）、删除（`REMOVED`）与值变化（`CHANGED`），"
        "写入 `drift_report.csv`，表头为 `path,key,kind,old_val,new_val`：\n"
        "- `path` 为相对路径（如 `dev/svc_01.json`）；\n"
        "- `ADDED` 时 `old_val` 留空，`REMOVED` 时 `new_val` 留空；\n"
        "- 按 `(path, key)` 字典序升序排列。"
    )
    exp = {"file": "drift_report.csv",
           "header": ["path", "key", "kind", "old_val", "new_val"],
           "rows": drifts, "ordered": True,
           # 配置值可能是整数字面量，也可能是 "on"/"off" 等文本；按原字符串比较，不推定列类型。
           "numeric": {}}
    return prompt, ws, exp, "self_o_region"


def pipe_codeindex(rng):
    ws = {}
    owners = ["alice", "bob", "chen", "diana", "eric"]
    internal_mods = [f"mod_{i:02d}" for i in range(1, 16)]
    weights = [1.0 / (i + 1.2) for i in range(len(internal_mods))]
    todo_counts = {o: {"P1": 0, "P2": 0} for o in owners}
    fan_in = Counter()
    # 100 Python + 30 JS files under src/, plus 15 docs/*.md distractors
    for idx in range(100):
        sub = rng.choice(["core", "api", "jobs", "util", "data"])
        lines = [f'"""Module file_{idx:03d}."""']
        picked = rng.sample(internal_mods, rng.randrange(1, 4))
        for m in picked:
            if rng.random() < 0.5:
                lines.append(f"from pkg.{m} import run_{m}")
            else:
                lines.append(f"import pkg.{m}")
            fan_in[m] += 1
        # Fake string literal TODO (must NOT be counted!)
        if rng.random() < 0.25:
            lines.append('NOTE = "TODO(alice, P1): string literal should be ignored"')
        for _ in range(rng.choice([0, 0, 1, 2])):
            o = rng.choice(owners)
            prio = rng.choice(["P1", "P2"])
            lines.append(f"# TODO({o}, {prio}): refactor handler {idx}")
            todo_counts[o][prio] += 1
        lines.append("def handle(x):\n    return x\n")
        ws[f"src/{sub}/file_{idx:03d}.py"] = "\n".join(lines) + "\n"
    for idx in range(30):
        lines = [f"// JS module js_{idx:02d}"]
        for _ in range(rng.choice([0, 1, 2])):
            o = rng.choice(owners)
            prio = rng.choice(["P1", "P2"])
            lines.append(f"// TODO({o}, {prio}): tighten timeout {idx}")
            todo_counts[o][prio] += 1
        if rng.random() < 0.3:
            lines.append('const msg = "// TODO(bob, P1): ignore inside string";')
        lines.append("export function ping() { return 1; }\n")
        ws[f"src/web/js_{idx:02d}.js"] = "\n".join(lines) + "\n"
    for idx in range(15):
        ws[f"docs/note_{idx:02d}.md"] = (
            f"# Note {idx}\n"
            "from pkg.mod_15 import fake\n"
            "# TODO(alice, P1): docs file must be ignored\n"
        )
    top5 = [m for m, _ in sorted(fan_in.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    total_p1 = sum(v["P1"] for v in todo_counts.values())
    total_p2 = sum(v["P2"] for v in todo_counts.values())
    prompt = (
        "当前目录包含 `src/`（100 个 `.py` 和 30 个 `.js` 源码文件）以及 `docs/`（15 个文档，需忽略）。\n"
        "请只扫描 `src/` 下的 `.py` 与 `.js` 文件，生成严格结构的 `code_audit.json`（不要包含多余顶层键）：\n"
        "- `total_p1` / `total_p2`：注释行中的 `TODO(<owner>, P1)` / `TODO(<owner>, P2)` 总数（仅统计以 `#` 或 `//` 开头的真实注释，忽略字符串字面量与 `docs/`）；\n"
        "- `by_owner`：对象 `{owner: {\"P1\": n1, \"P2\": n2}}`，包含所有出现过的 owner；\n"
        "- `top5_modules`：`src/**/*.py` 中被 `from pkg.<mod> import ...` 或 `import pkg.<mod>` 引用次数最多的前 5 个内部模块名列表（按次数降序，同次数按模块名字典序升序）。"
    )
    exp = {"file": "code_audit.json",
           "json": {"total_p1": total_p1, "total_p2": total_p2, "by_owner": todo_counts, "top5_modules": top5}}
    return prompt, ws, exp, "self_json_strict"


def pipe_reconcile(rng):
    ws = {}
    channels = ["ch_a", "ch_b", "ch_c", "ch_d"]
    currencies = ["CNY", "USD"]
    # Generate 450 logical orders, some with revisions & duplicates & voids spread across 60 daily CSVs
    records = defaultdict(list)  # (ch, day) -> list of csv rows
    latest = {}  # order_id -> (rev, updated_at, ch, cur, kind, cents, status)
    for i in range(1, 451):
        oid = f"{i:06d}"  # Leading zeros!
        ch = rng.choice(channels)
        cur = rng.choice(currencies)
        kind = rng.choices(["CAPTURE", "REFUND"], [80, 20])[0]
        cents = rng.randrange(100, 50000)
        n_revs = rng.choices([1, 2, 3], [60, 30, 10])[0]
        for rev in range(1, n_revs + 1):
            day = min(15, rng.randrange(1, 13) + rev - 1)
            upd = f"2026-10-{day:02d}T{10 + rev:02d}:00:00Z"
            st = "VOID" if (rev == n_revs and rng.random() < 0.12) else "POSTED"
            c_val = cents if rev == 1 else max(100, cents + rng.randrange(-50, 51))
            row = [oid, ch, cur, kind, f"{c_val / 100:.2f}", str(rev), upd, st]
            records[(ch, day)].append(row)
            if rng.random() < 0.15:  # exact duplicate export in another day file
                records[(ch, min(15, day + 1))].append(row)
            prev = latest.get(oid)
            if prev is None or (rev, upd) > (prev[0], prev[1]):
                latest[oid] = (rev, upd, ch, cur, kind, c_val, st)
    for ch in channels:
        for day in range(1, 16):
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\r\n")
            w.writerow(["order_id", "channel", "currency", "kind", "amount", "rev", "updated_at", "status"])
            rlist = records[(ch, day)]
            rng.shuffle(rlist)
            w.writerows(rlist)
            ws[f"settlements/{ch}/day_{day:02d}.csv"] = b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")
    agg = defaultdict(lambda: [0, 0])  # (ch, cur) -> [valid_orders, net_cents]
    for oid, (_rev, _upd, ch, cur, kind, cents, st) in latest.items():
        if st == "VOID":
            continue
        agg[(ch, cur)][0] += 1
        agg[(ch, cur)][1] += cents if kind == "CAPTURE" else -cents
    rows = [[ch, cur, str(v[0]), f"{v[1] / 100:.2f}"] for (ch, cur), v in sorted(agg.items())]
    prompt = (
        "`settlements/` 下有 60 个分渠道日结 CSV 文件（`settlements/ch_*/day_XX.csv`，全部为 UTF-8 BOM + CRLF），"
        "表头为 `order_id,channel,currency,kind,amount,rev,updated_at,status`。\n"
        "注意：`order_id` 带前导零（必须按字符串处理），同一订单可能在多个日结文件里重复导出或出现多个修订版本（`rev`）。\n"
        "请按以下规则对账并输出 `reconciled.csv`（表头 `channel,currency,valid_orders,net_amount`，按 `(channel, currency)` 升序）：\n"
        "1. 按 `order_id` 去重，只保留 `rev` 最大的一条（`rev` 相同时取 `updated_at` 字典序更大的一条）；\n"
        "2. 剔除最终状态为 `status == \"VOID\"` 的订单；\n"
        "3. 按 `(channel, currency)` 汇总有效订单数 `valid_orders` 和净结算金额 `net_amount`（`CAPTURE` 计正、`REFUND` 计负，保留 2 位小数，须避免浮点误差）。"
    )
    exp = {"file": "reconciled.csv",
           "header": ["channel", "currency", "valid_orders", "net_amount"],
           "rows": rows, "ordered": True,
           "numeric": {"valid_orders": {"decimals": 0}, "net_amount": {"decimals": 2}}}
    return prompt, ws, exp, "self_o_region"


REPOS = [
    ("ledger", repo_ledger),
    ("scheduler", repo_scheduler),
    ("acl", repo_acl),
    ("cache", repo_cache),
    ("query", repo_query),
    ("migrate", repo_migrate),
]

PIPES = [
    ("logagg", pipe_logagg),
    ("cfgdiff", pipe_cfgdiff),
    ("codeindex", pipe_codeindex),
    ("reconcile", pipe_reconcile),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks"))
    a = ap.parse_args()
    rows = []
    for name, fn in REPOS:
        rng = random.Random(f"{SEED}-repo-{name}-0")
        prompt, ws, hidden, test_files = fn(rng)
        tid = f"code-repo-{name}-0"
        rows.append(write_task(a.out, tid, {
            "dimension": "编程",
            "source": "自建多文件微型工程修 Bug",
            "source_id": f"repo/{name}#0",
            "stratum": name,
            "grader": "repo_python",
            "test_files": test_files,
            "prompt": prompt,
            "timeout_s": 1800,
        }, ws, hidden))
    for name, fn in PIPES:
        rng = random.Random(f"{SEED}-pipe-{name}-0")
        prompt, ws, exp, grader = fn(rng)
        tid = f"pipe-batch-{name}-0"
        rows.append(write_task(a.out, tid, {
            "dimension": "日常办公",
            "source": "自建批量文件管线任务",
            "source_id": f"pipe/{name}#0",
            "stratum": name,
            "grader": grader,
            "prompt": prompt,
            "timeout_s": 1200,
        }, ws, {"expected.json": json.dumps(exp, ensure_ascii=False)}))
    print(f"generated {len(rows)} plugin_v1 tasks -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
