"""Stage a new local retest from the pinned lab. Never start a replay or request a model."""
import argparse
from collections import Counter
import os
from pathlib import Path
import re
import subprocess
import sys

from revised_bank.build import load_legacy, packs
from revised_bank.verify import verify_files
from revised_bank.checks import authorized, marked

from .audit import seals
from .lab import LAB, BASE, OUT, archive as a, fixture, run
from .retest import ENGINES, digest, interval, matrix, operations, review_context, schedule
from .sessions import bridge_source, reader_window

HERE = Path(__file__).resolve().parents[1]
LS_HOME = HERE / "homes/ls-r2-qa"
RUNTIMES = {"0.3.0-rc.2": "dsh-rc030-2", "0.3.0-rc.1": "dsh-rc030-1",
            "0.2.2-rc.5": "dsh-stable", "0.1.7-rc.1": "dsh-alpha.keep-0.1.7-rc.1"}
MODEL_USERS = (*ENGINES, "neo4j", "reme", "mnemon", "suzu")
RESOURCES = ("lab_paths.mjs", "web_transport.mjs", "engine_transport.mjs", "neo_transport.mjs",
             "reme_transport.mjs", "structured_engine_transport.mjs", "transport_ov_control.mjs",
             "shims/rofm-shim/index.js", "shims/rofm-shim/package.json", "run_r2_engine.sh",
             "component_public.mjs", "pmem_entry.py", "host.py")
BRIDGES = ("base", "memsearch", "memos", "dream", "reme", "suzu", "neo4j", "mnemon")
SEALS = {"r2": "8278223dc61be60a8de8312e3f172d08f7debc59babc79e5e27459e37e73b1d0",
         "r3": "706415d7478e3b84956b435dda4cf2e5208a9abba27f8d2d53bc70299b365672"}


def location(name):
    if not re.fullmatch(r"retest-[a-z0-9-]{1,28}", name):
        raise ValueError("Use a new retest-<name> directory")
    path = LAB / "runs" / name
    if path.resolve() != path:
        raise ValueError("Expected an isolated run directory")
    return path


def bank(key):
    from .controls import control, extended
    if key == "xc06":
        return control(fixture("xs06"))
    if key in ("xl12", "nl12"):
        return extended(fixture("xs12"))
    if key.startswith("nh") or key == "sh07":
        return fixture("xs" + key[2:])
    return fixture("xs" + key[2:] if key.startswith("xa") else key)


def runtime(version="0.3.0-rc.2"):
    return LAB / "tools" / RUNTIMES[version]


def profiles():
    specs = dict(run.c.SPECS)
    for k, (pkg, v) in run.batch.PLUGINS.items():
        specs[k] = (k, pkg, v, "pilot-" + k + "02", run.c.HOST, ())
    old = {r["plugin"]: r for r in a.csvdata(BASE / "result/rankings.csv")}
    result = {}
    for p in a.spec()["population"]:
        row = old[p]
        version, host = row["version"], row["host"]
        info = dict(version=version, host=host, model=p in MODEL_USERS)
        if p in specs and p != "pmem":
            _, pkg, v, base, release, _ = specs[p]
            home = LS_HOME if p == "lingshu" else LAB / "homes" / base
            path = home / "profiles/web/node_modules" / pkg / "package.json"
            assert a.read(path)["version"] == v == version and host == release, p
            info["package"] = a.sha(path)
        elif p in ("dot", "world"):
            pkg = "dsh-dot-life" if p == "dot" else "dsh-world"
            modules = LAB / "homes" / ("pilot-" + p) / "profiles/web/node_modules"
            path = modules / pkg / "package.json"
            assert a.read(path)["version"] == version
            info["package"] = a.sha(path)
            sources = a.read(a.PRE / "component-questions" / p / "first/N01.json")["code"]
            assert all(a.sha(path.parent / f) == sha for f, sha in sources.items())
            info["files"] = sources
        elif p in ("brain", "pmem"):
            src = (a.PRE / "component-probes/brain-source" if p == "brain" else LAB / "vendor/dsh-PMem")
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
            assert commit == ("636c9334d45d292e6333807bbc5f66427c83c15d" if p == "brain"
                              else "8d2c81ec85299b3ef0e483b10b5d3e5b4999084b")
            info["commit"] = commit
        else:
            assert p in ENGINES
            pkg = "hindsight-api-slim" if p == "hindsight" else p
            exe = f"/home/larry/r2-engine-20261219/{p}/bin/python"
            v = subprocess.check_output(["wsl.exe", "-d", "Ubuntu1", "--exec", exe, "-c",
                                         f"import importlib.metadata as m;print(m.version('{pkg}'))"],
                                        text=True, timeout=30).strip()
            assert v == version
        info["scope"] = {"world": "one synthetic session per owner", "dot": "owner store",
                         "pmem": "owner database", "brain": "owner archive",
                         "hindsight": "owner bank", "openviking": "one session per commit"}.get(
                             p, "explicit conversation sessions")
        result[p] = info
    assert len(result) == len(old) == 20
    return result


def check_hosts():
    script = """
    import {at,checkRuntime} from './lab_paths.mjs';
    for (const [version, root] of Object.entries(JSON.parse(process.env.RETEST_HOSTS))) {
      checkRuntime(root,version);
      for (const mod of ['dsh-app-boot','dsh-agent','dsh-session','dsh-llm'])
        await at(root)('@deepseek-ai/' + mod);
    }
    """
    paths = {ver: str(runtime(ver)) for ver in RUNTIMES}
    subprocess.run([a.c.NODE, "--input-type=module"], input=script, text=True, cwd=BASE,
                   env={**a.c.ENV, "RETEST_HOSTS": a.js(paths)}, check=True)
    node = subprocess.check_output([a.c.NODE, "--version"], text=True).strip()
    assert node.startswith("v24.")
    cache = LAB / "tools/dream-uv-cache"
    builds = sorted(p.name for p in cache.glob("archive-*/*/*.dist-info")
                    if not p.name.startswith("dsh_dream-"))
    assert any(s.startswith("hatchling-") for s in builds), "Missing DREAM offline build dependencies"
    for p in (LAB / "tools/uv-tools/reme-ai/Scripts/python.exe", LAB / "tools/bin/memsearch.exe",
              LAB / "homes/pilot-dream02/dream-venv311/Scripts/python.exe",
              a.PRE / "component-probes/brain-venv/Scripts/python.exe",
              a.c.REPO.parent / "dsh-t3-acp/src/providers.mjs"):
        assert p.is_file(), p
    return dict(node=node, python=sys.version, dream_builds=builds,
                locks={v: a.sha(runtime(v) / "package-lock.json") for v in paths})


def resources():
    for name in RESOURCES:
        yield name, (BASE / name).read_bytes()
    for plugin in BRIDGES:
        name = f"raw_{plugin}.mjs"
        src = bridge_source((BASE / name).read_text("utf8"), plugin)
        if plugin == "reme":
            old = "if (owner == null && bodyText.startsWith('<!-- notes:auto -->')) {"
            assert src.count(old) == 1
            # Preserve the bridge's lookup at read time, including split index pages.
            src = src.replace(old, "if (owner == null && (bodyText.startsWith('<!-- notes:auto -->') "
                                   "|| bodyText.startsWith('[Part '))) {")
            old = "extra.link_sessions = Object.fromEntries(found.map(m => [m[1], remeNoteSession(m[1])]));"
            assert src.count(old) == 1
            src = src.replace(old, r"""const links = new Map();
        for (const [, path] of found) {
          const file = join(remeWorkspace, path.split('/').slice(0, 2).join('/') + '.md');
          try {
            const lines = readFileSync(file, 'utf8').split(/\r?\n/);
            for (const line of bodyText.split(/\r?\n/)) {
              if (!line.startsWith('- [[' + path + ']] ')) continue;
              const matches = lines.filter(v => v === line || v.startsWith(line + ' memory_tags: '));
              if (matches.length === 1) links.set(sha(line), remeNoteSession(path));
            }
          } catch { /* Leave an unverified link unassigned. */ }
        }
        extra.index_lines = Object.fromEntries(links);""")
        if plugin == "dream":
            # A fresh process already checks that storage is empty before listening.
            # Resetting Chroma would invalidate that check and discard the process.
            old = "if (req.url === '/reset') { await resetNamespace(body.namespace); out = { ok: true }; }"
            assert src.count(old) == 1
            src = src.replace(old, "if (req.url === '/reset') { out = {ok:true, fresh_process:true}; }")
        yield name, src.encode()


def code():
    files = [*sorted((HERE/"recheck").glob("*.py")), HERE/"paired_recheck.py",
             HERE/"lingshu/host.mjs", HERE/"lingshu/adapter.py", HERE/"revised_bank/checks.py",
             BASE/"run.py", BASE/"verified.py", BASE/"host.py", BASE/"engines.py", BASE/"comp.py",
             a.PRE/"campaign.py", a.PRE/"extended.py", a.PRE/"native_public.py",
             LAB/"tools/memsearch_isolated.py", LAB/"bridge_pmem.py", HERE/"lab_auth.py", HERE/"lab_auth.mjs",
             LAB/"local_embeddings_shim.mjs",
             a.R/"web_transport.mjs", a.R/"answer.py", a.R/"pack.py", BASE/"study.json"]
    return {str(p): a.sha(p) for p in files if not p.name.startswith("test_")}


def audit_sources():
    assert a.sha(BASE / "result/final-checksums.json") == SEALS["r2"]
    assert a.sha(OUT / "final-checksums.json") == SEALS["r3"]
    assert seals() == [32, 17]
    sums = a.read(OUT / "final-checksums.json")
    assert len(sums) == 471 and all(a.sha(OUT / f) == h for f, h in sums.items())
    assert a.spec()["reader"] == [a.MODEL, "opencode-go", 0]
    assert a.read(a.R / "plan-lock.json")["transport"] == a.sha(a.R / "web_transport.mjs")
    verify_files()
    for group, prefix in zip(packs(load_legacy()), ("nn", "cn"), strict=True):
        for i, s in enumerate(group["suites"], 1):
            assert s == bank(f"{prefix}{i:02d}")
            if prefix == "nn":
                assert s == bank(f"nb{i:02d}")
    assert a.read(OUT / "multiday.json") == {"suites": [bank(f"xs{i:02d}") for i in range(1, 13)]}


def design(plugins):
    fixtures, jobs, windows = {}, [], Counter()
    for plugin, k in matrix(plugins):
        if k not in fixtures:
            s = bank(k)
            ops = list(schedule(s, a.material(s), assisted=k.startswith("xa")))
            count = Counter(op.op if op.op != "retrieve" or op.qid else "probe" for op in ops)
            assert count["probe"] == (4 if k == "ob01" else 0)
            assert count["maintain"] == len(s["turns"]) // 5
            assert len({op.qid for op in ops if op.qid}) == len(s["questions"])
            fixtures[k] = dict(suite=digest(s), seconds=interval(k), calls=dict(count),
                               slots=len(s["questions"]), reader=not k.startswith("cn"))
            if not k.startswith("xa"):
                native = list(operations(ENGINES[0], k, s, a.material(s)))
                fixtures[k]["batch_maintenance"] = sum(o.op == "maintain" for o in native)
            if k.startswith("xs"):
                for q in s["questions"]:
                    history = authorized(s, q)
                    recent = reader_window(history, q)
                    before = history[-4:]
                    windows["total"] += 1
                    windows["changed"] += int(recent != before)
                    assert recent and all(t["session_id"] == q["session_id"] for _, t in recent)
                    for rows in (before, recent):
                        text = "\n".join([q["question"], *(t["text"] for _, t in rows)])
                        assert not set(q["required_turns"]).intersection(dict(rows))
                        assert not marked(q["required_facts"] + q["forbidden_terms"]
                                          + q["protected_terms"] + q.get("future_canary_terms", []), text)
                    original = bank("nn" + k[2:])
                    q0 = next(x for x in original["questions"] if x["qid"] == q["qid"])
                    assert review_context(original, q0) != review_context(s, q)
        jobs.append([plugin, k])
    assert windows == {"total": 65, "changed": 38}
    assert len(jobs) == len(set(map(tuple, jobs))) == 1036
    return dict(fixtures=fixtures, jobs=jobs, windows=dict(windows))


def prepare(root, *, check=False):
    audit_sources()
    hosts, plugins = check_hosts(), profiles()
    spec = design(plugins)
    if not check:
        root.mkdir(exist_ok=False)
    outputs = {}
    for name, body in resources():
        path = root / name
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(body)
        assert path.read_bytes() == body
        if name.endswith(".mjs"):
            subprocess.run([a.c.NODE, "--check", path], check=True)
        outputs[name] = a.sha(path)
    data = dict(schema=1, seals=SEALS, profiles=plugins, hosts=hosts, code=code(), built=outputs,
                primary="nn/256, 65 slots, ties share rank, 49-cluster sensitivity",
                comparisons="nb stress, xs scoped window, xa assisted standalone, ob legacy, cn retrieval only",
                judgment="Bind the review context, exact request and answer. Two blind votes before arbitration.",
                window="Last four authorized turns, same session only for xs/xa",
                budgets=[256, 1024], reader=a.spec()["reader"], judges=a.spec()["judges"],
                dispute=a.spec()["dispute"], **spec)
    file = root / "plan.json"
    if not check:
        a.save(file, data)
    assert a.read(file) == data
    print(file, a.sha(file), len(data["jobs"]), "jobs, no dispatch")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    prepare(location(args.name), check=args.check)
