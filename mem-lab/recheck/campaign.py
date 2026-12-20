"""Prepare or check P1 offline. Only the explicit 'run' command starts scored replays."""
import argparse
from collections import Counter
from pathlib import Path
import subprocess
import sys

from paired_recheck import validate_bank
from revised_bank.checks import authorized, marked

from .controls import PILOT_ALTERNATIVES, TRACKS, TREATMENTS, bridges, profile, selected_jobs
from .lab import BASE, LAB, archive as a
from .preflight import (HERE, SEALS, audit_sources, bank, check_hosts, code, design, location,
                        profiles, resources, runtime)
from .protocol import BUDGETS
from .regression import BASELINE, recovered_sources, regression
from .retest import digest, interval, operations
from .sessions import reader_window

REVIEWERS = {"A": "gpt-6.3-astra high", "B": "gemini-4-neon high"}


def source_files():
    """Snapshot executable inputs only. Never copy a profile, environment, DB or credential."""
    files = set(map(Path, code()))
    for directory in ("revised_bank", "../mem-bench/harness", "../mem-bench/adapters",
                      "../mem-bench/adapters/plugins", "../mem-bench/judges", "../mem-bench/scoring"):
        files.update((HERE / directory).resolve().glob("*.py"))
    files.update([HERE / "public_replay.py", HERE / "blind_sampling.py",
                  a.c.REPO.parent / "dsh-t3-acp/src/providers.mjs",
                  a.R / "web_transport.mjs", a.R / "dataset/checks.py", a.LIVE / "public_plan.py",
                  LAB / "lab_paths.mjs", a.PRE / "support/memsearch/win-fallback/sitecustomize.py"])
    for path, modules in (
        (BASE, "dispatch archived_note note_proof respond"),
        (a.R, "design replay_v2 replay evidence"),
        (a.PRE, "native_engines native_cohort brain_probe component_cohort component_projection "
                "followup_eval long_public public_engines"),
        (a.PRE.with_name("plugin-pair-20261218-r1"), "batch recovery scenarios experiment reader blind"),
    ):
        files.update(path / (name + ".py") for name in modules.split())
    return {str(f): a.sha(f) for f in sorted(files) if not f.name.startswith("test_")}


def plugin_files():
    """Also pin the changed paths' implementation files, beyond package versions."""
    modules = LAB / "homes"
    suzu = modules / "pilot-suzu/profiles/web/node_modules/dsh-suzu-memory"
    service = suzu / "node_modules/@suzu-memory/service/src"
    files = [modules / "pilot-meow02/profiles/web/node_modules/meow-memory/lib/index.js",
             modules / "pilot-rofm/profiles/web/node_modules/dsh-rofm/lib/recall-tool.js",
             modules / "pilot-memu02/profiles/web/node_modules/dsh-memu-memory/lib/tools.js",
             suzu / "src/index.mjs", suzu / "src/runtime.mjs", service / "search-session.mjs",
             service / "maintenance-operations.mjs"]
    files.extend((modules / "pilot-dot/profiles/web/node_modules/dsh-dot-life/src/memory-main").glob("*.js"))
    return {str(f): a.sha(f) for f in sorted(files)}


def blueprint(plugins, scope="full"):
    # Also retain the original 65-window checks; do not schedule the full R3 matrix.
    base = design(plugins)
    tasks = list(selected_jobs(plugins, scope))
    assert set(plugins) == set(TREATMENTS) and len(tasks) == len(set(tasks))
    if scope == "full":
        assert len(tasks) == 445
        assert {t for t in tasks if t[1][:2] in ("xs", "xa", "ob")} == {
            (p, k) for p, k in base["jobs"] if k[:2] in ("xs", "xa", "ob")}
    else:
        assert len(tasks) == 102
        assert Counter(k[:2] for _, k in tasks) == dict(xs=53, xc=20, sh=1, nh=24, xl=2, nl=2)
    fixtures, treatments = {}, {}
    counts = Counter()
    for p, k in tasks:
        suite = bank(k)
        ops = list(operations(p, k, suite, a.material(suite)))
        questions = suite["questions"]
        assert {x.qid for x in ops if x.qid} == {q["qid"] for q in questions}
        if k not in fixtures and k[:2] not in ("xa", "ob"):
            validate_bank({"suites": [suite]})
            for q in questions:
                recent = reader_window(authorized(suite, q), q)
                text = "\n".join([q["question"], *(t["text"] for _, t in recent)])
                assert not set(q["required_turns"]).intersection(dict(recent))
                assert not marked(q["required_facts"] + q["forbidden_terms"] + q["protected_terms"], text)
            if k in ("xl12", "nl12"):
                assert a.token_len("\n".join(t["text"] for t in suite["turns"])) > max(BUDGETS)
        reader = k != "sh07"
        slots = len(questions) * len(BUDGETS) if reader else 0
        spec = dict(suite=digest(suite), seconds=interval(k), turns=len(suite["turns"]),
                    questions=len(questions), slots=slots, reader=reader)
        assert fixtures.setdefault(k, spec) == spec
        treatments[f"{p}/{k}"] = dict(**profile(p, k), operations=dict(Counter(x.op for x in ops)))
        counts[k[:2]] += slots
    if scope == "full":
        assert sum(counts.values()) == 5690
        assert sum(counts[k] for k in ("xs", "xa", "ob")) == 4990
    else:
        assert counts == dict(xs=730, xc=400, sh=0, nh=260, xl=20, nl=20)
    return dict(scope=scope, jobs=[list(t) for t in tasks], fixtures=fixtures, windows=base["windows"],
                treatments=treatments, slots=dict(counts), tracks={k: TRACKS[k] for k in counts})


def prepare(root, scope="full"):
    if root.exists():
        raise FileExistsError(root)
    audit_sources()
    hosts, plugins = check_hosts(), profiles()
    spec = blueprint(plugins, scope)
    sources = source_files()
    report, experiment = regression()
    root.mkdir()
    built = {}

    def add(name, body):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(body)
        built[name] = a.sha(path)

    for name, body in bridges(resources()):
        add(name, body)
        if name.endswith((".mjs", ".js")):
            subprocess.run([a.c.NODE, "--input-type=module", "--check"], input=body, check=True)
    # Filename includes the content digest so different revisions cannot share a name.
    snapshots = {}
    for file, h in sources.items():
        name = "source/" + h + "/" + Path(file).name
        if name not in built:
            add(name, Path(file).read_bytes())
        assert built[name] == h
        snapshots[file] = name
    for k, fixture in spec["fixtures"].items():
        data = bank(k)
        assert digest(data) == fixture["suite"]
        add(f"fixtures/{k}.json", a.js(data).encode())
    for label, body in recovered_sources().items():
        add(f"historical/{label}/p0_reader.py", body)
    add("regression.json", a.js(report).encode())
    add("notice.json", a.js(experiment).encode())
    assert a.spec()["judges"] == " and ".join(REVIEWERS.values())
    data = dict(schema=2, name=root.name, seals=SEALS, baseline=BASELINE, profiles=plugins, hosts=hosts,
                host_counts=dict(Counter(v["host"] for v in plugins.values())),
                code=sources, snapshots=snapshots, plugin_files=plugin_files(), built=built,
                primary=("xs only; 65 each, ties share rank, macro49 separately; controlled, logical days"
                         if scope == "full" else
                         "supplement only; complete xs for memu, rofm, suzu; no new population ranking"),
                pilot_alternatives=PILOT_ALTERNATIVES,
                budgets=list(BUDGETS), reader=a.spec()["reader"], judges=a.spec()["judges"], reviewers=REVIEWERS,
                dispute=a.spec()["dispute"], judgment="full history and rubric + exact request + exact answer",
                notice=dict(pairs=len(experiment), repetitions=2, excluded_from_rank=True),
                **spec)
    a.save(root / "plan.json", data)
    a.save(root / "seal.json", dict(name=root.name, plan=a.sha(root / "plan.json"), schema=2))
    verify(root)
    return data


def verify(root, *, full=False):
    plan = a.read(root / "plan.json")
    assert a.read(root / "seal.json") == dict(name=root.name, plan=a.sha(root / "plan.json"), schema=2)
    assert plan["schema"] == 2 and plan["name"] == root.name and plan["seals"] == SEALS
    population = a.spec()["population"]
    assert set(plan["profiles"]) == set(population)
    assert plan["jobs"] == [list(t) for t in selected_jobs(population, plan["scope"])]
    assert plan["reviewers"] == REVIEWERS and plan["reader"] == a.spec()["reader"]
    assert plan["baseline"] == BASELINE and plan["code"] == source_files()
    assert plan["plugin_files"] == plugin_files()
    assert plan["snapshots"].keys() == plan["code"].keys()
    for name, expected in plan["built"].items():
        path = root / name
        assert path.resolve().is_relative_to(root) and a.sha(path) == expected, name
    for file, name in plan["snapshots"].items():
        assert plan["built"][name] == plan["code"][file]
    for version, h in plan["hosts"]["locks"].items():
        assert a.sha(runtime(version) / "package-lock.json") == h
    if full:
        audit_sources()
        current = profiles()
        assert plan["hosts"] == check_hosts() and plan["profiles"] == current
        assert all(plan[k] == v for k, v in blueprint(current, plan["scope"]).items())
        for name, body in bridges(resources()):
            assert (root / name).read_bytes() == body
        report, experiment = regression()
        assert report == a.read(root / "regression.json")
        assert experiment == a.read(root / "notice.json")
    return plan


def completed(root, plugin, key):
    matches = list((root / "runs" / plugin).glob(key + "-*/done.json"))
    if len(matches) > 1:
        raise ValueError(f"Multiple completed attempts for {plugin}/{key}")
    return matches[0].parent if matches else None


def progress(root, plan, *, validate=False):
    from .capture import verify_capture
    done = 0
    for plugin, key in plan["jobs"]:
        folder = completed(root, plugin, key)
        if not folder:
            continue
        if validate:
            attempt = a.read(folder / "done.json")["attempt"]
            verify_capture(root, plan, folder, plugin, key, attempt, bank(key))
        done += 1
    return done


def run(root, plan, limit):
    """Serial, resumable. No inherited concurrent scheduler, storage purge or WSL shutdown."""
    remaining = limit
    for plugin, key in plan["jobs"]:
        if (root / "STOP").exists() or remaining == 0:
            return
        if completed(root, plugin, key):
            continue
        if any((root / "runs" / plugin).glob(key + "-*")):
            raise RuntimeError(f"Review incomplete {plugin}/{key} before retrying with --attempt")
        command = [sys.executable, "-B", "-X", "utf8", "-m", "recheck.capture", root.name, plugin, key]
        subprocess.run(command, cwd=HERE, check=True)
        subprocess.run([*command, "--check"], cwd=HERE, check=True)
        remaining -= 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("action", choices=["prepare", "check", "status", "run"])
    parser.add_argument("--limit", type=int, default=1, help="Maximum new capture jobs for 'run'")
    parser.add_argument("--scope", choices=("full", "focused"), help="Only for prepare. Sealed thereafter.")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("Expected a positive limit")
    root = location(args.name)
    if args.scope and args.action != "prepare":
        parser.error("A prepared campaign already has a sealed scope")
    plan = (prepare(root, args.scope or "full") if args.action == "prepare"
            else verify(root, full=args.action in ("run", "check")))
    done = progress(root, plan, validate=args.action in ("run", "check"))
    if args.action == "run":
        run(root, plan, args.limit)
        done = progress(root, plan)
    print(root, a.sha(root / "plan.json"), f"{done}/{len(plan['jobs'])} complete", plan["slots"])


if __name__ == "__main__":
    main()
