"""v0.2.3 fix3-core: sealed generator structure leaks (N-2), secret strength (N-8), signed
sealed manifest + formal main-suite gate (N-4), sealed migration units (old DS-06), template
family clone detection and all-type window audit (N-9)."""

from __future__ import annotations

import collections
import hashlib
import hmac
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import datasets.generate_sealed_blueprint as G  # noqa: E402
from harness.dataset_audit import audit_dataset_file  # noqa: E402
from scoring.sealed_manifest import (  # noqa: E402
    MANIFEST_KEYS,
    check_formal_main_suite,
    check_secret_strength,
    verify_sealed_manifest,
)
from test_v24_sealed_data import make_private_pool, strong_secret  # noqa: E402

POOL = make_private_pool(random.Random(4711))
SECRET = strong_secret("fix3-core-sealed-tests")
SUITE = G.build_sealed_suite(seed=SECRET, private_pool=POOL)


def _ev_turns(turns):
    out = collections.defaultdict(list)
    for i, t in enumerate(turns, 1):
        ev = t["metadata"].get("evidence_group_id")
        if ev:
            out[ev].append(i)
    return out


class TestSealedLayout(unittest.TestCase):
    def test_session_ids_and_qids_are_opaque(self):
        for t in SUITE["turns"]:
            self.assertRegex(t["session_id"], r"^s_[0-9a-f]{12}$")
            self.assertNotRegex(t["session_id"], r"_(a|b|noise|conflict|forget)$")
        for q in SUITE["questions"]:
            self.assertRegex(q["qid"], r"^q_[0-9a-f]{12}$")
        # sessions span mixed content: noise and evidence share sessions
        kinds = collections.defaultdict(set)
        for t in SUITE["turns"]:
            kinds[t["session_id"]].add(bool(t["metadata"].get("evidence_group_id")))
        self.assertTrue(any(len(v) == 2 for v in kinds.values()))

    def test_every_question_escapes_recent_windows_with_variable_gap(self):
        ev = _ev_turns(SUITE["turns"])
        gaps = []
        for q in SUITE["questions"]:
            for e in q["required_evidence_groups"]:
                gaps.append(q["cutoff_turn"] - max(i for i in ev[e] if i <= q["cutoff_turn"]))
        self.assertGreaterEqual(min(gaps), G.SEALED_GAP_RANGE[0])
        self.assertGreater(len(set(gaps)), 20)  # not a constant distance
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.json"
            p.write_text(json.dumps(SUITE, ensure_ascii=False), encoding="utf-8")
            rep = audit_dataset_file(p, recent_window_turns=10)
        self.assertEqual(rep.inside_recent_window_all_types_qids, [])
        self.assertEqual(rep.logical_time_regressions, 0)

    def test_gap_is_variable_per_main_question(self):
        ev = _ev_turns(SUITE["turns"])
        gaps = [q["cutoff_turn"] - max(i for i in ev[q["required_evidence_groups"][0]] if i <= q["cutoff_turn"])
                for q in SUITE["questions"] if q["required_evidence_groups"] and not q.get("is_paraphrase")
                and not q.get("is_multihop")]
        self.assertGreater(len(set(gaps)), 15)

    def test_groups_are_interleaved(self):
        owner = [t["metadata"].get("fact_group_id") if t["metadata"].get("evidence_group_id") else None
                 for t in SUITE["turns"]]
        pos = collections.defaultdict(list)
        for i, g in enumerate(owner):
            if g:
                pos[g].append(i)
        two = [p for p in pos.values() if len(p) == 2]
        interleaved = sum(1 for a, b in two if any(o and o != owner[a] for o in owner[a + 1:b]))
        self.assertGreater(interleaved / len(two), 0.5)

    def test_type_attacks_near_chance(self):
        qs, turns = SUITE["questions"], SUITE["turns"]
        maj = collections.Counter(q["question_type"] for q in qs).most_common(1)[0][1] / len(qs)
        turn_group = {i: t["metadata"].get("fact_group_id") for i, t in enumerate(turns, 1)
                      if t["metadata"].get("evidence_group_id")}
        role = {q["fact_group_id"]: q["question_type"] for q in qs if not q.get("is_multihop")}

        def most_recent(q):
            for i in range(q["cutoff_turn"], 0, -1):
                g = turn_group.get(i)
                if g and turns[i - 1]["subject_id"] == q["subject_id"]:
                    return role[g]
            return "answerable"

        acc = sum(most_recent(q) == q["question_type"] for q in qs) / len(qs)
        self.assertLessEqual(acc, maj)  # v0.2.2: 0.929 vs baseline 0.607

    def test_checkpoints_before_next_evidence(self):
        fg_turns = collections.defaultdict(list)
        for i, t in enumerate(SUITE["turns"], 1):
            md = t["metadata"]
            if md.get("evidence_group_id"):
                fg_turns[md["fact_group_id"]].append(i)
        n_checked = 0
        for ch in SUITE["state_chains"]:
            idx = fg_turns[ch["fact_group_id"]]
            for k, cp in enumerate(ch["checkpoints"]):
                self.assertGreaterEqual(cp["cutoff_turn"], idx[k])
                self.assertLessEqual(cp["cutoff_turn"], idx[k] + G.SEALED_CP_DELAY_MAX)
                if k + 1 < len(idx):
                    self.assertLess(cp["cutoff_turn"], idx[k + 1])
                n_checked += 1
        self.assertGreater(n_checked, 150)

    def test_role_quotas_preserved(self):
        c = collections.Counter(q["question_type"] for q in SUITE["questions"] if not q.get("is_paraphrase")
                                and not q.get("is_multihop"))
        self.assertEqual(c, {"answerable": 45, "partial": 15, "false_premise": 10, "expired": 10,
                             "conflict": 10, "boundary": 10})
        self.assertEqual(sum(1 for q in SUITE["questions"] if q.get("is_paraphrase")), 30)
        self.assertEqual(sum(1 for q in SUITE["questions"] if q.get("is_multihop")), 10)
        expected = {c["fact_group_id"]: c["checkpoints"][-1]["expected_value"] for c in SUITE["state_chains"]}
        for question in SUITE["questions"]:
            kind = question["question_type"]
            if kind in {"false_premise", "expired", "conflict"}:
                value = expected[question["fact_group_id"]]
                self.assertEqual(question["required_facts"], value if kind == "conflict" else [value])


class TestSecretStrength(unittest.TestCase):
    def test_rejects_weak_and_public(self):
        for bad in ("aaaaaaaaaaaaaaaa", "0000000000000000", "SEALED_BLUEPRINT_2026", "k3J!x9-private-secret-A",
                    "a" * 64, "ab" * 32, "0123456789" * 4):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    check_secret_strength(bad)
                with self.assertRaises(ValueError):
                    G.build_sealed_suite(seed=bad, private_pool=POOL)
        self.assertEqual(check_secret_strength(SECRET), SECRET.encode())

    def test_cli_refuses_seed_and_missing_secret(self):
        with tempfile.TemporaryDirectory() as td:
            pp = Path(td) / "pool.json"
            pp.write_text(json.dumps(POOL, ensure_ascii=False), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "MEMBENCH_SEALED_SECRET"}
            r = subprocess.run([sys.executable, "datasets/generate_sealed_blueprint.py", "--private-pool", str(pp),
                                "--out", str(Path(td) / "o.json")], cwd=ROOT, capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)
            env["MEMBENCH_SEALED_SECRET"] = SECRET
            r = subprocess.run([sys.executable, "datasets/generate_sealed_blueprint.py", "--private-pool", str(pp),
                                "--seed", SECRET, "--out", str(Path(td) / "o.json")], cwd=ROOT, capture_output=True,
                               text=True, env=env)
            self.assertEqual(r.returncode, 2)
            self.assertFalse((Path(td) / "o.json").exists())


class TestSealedBundleAndManifest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.root = Path(cls.td.name) / "bundle"
        with tempfile.TemporaryDirectory() as t2:
            pp = Path(t2) / "pool.json"
            pp.write_text(json.dumps(POOL, ensure_ascii=False), encoding="utf-8")
            env = dict(os.environ, MEMBENCH_SEALED_SECRET=SECRET)
            r = subprocess.run([sys.executable, "datasets/generate_sealed_blueprint.py", "--private-pool", str(pp),
                                "--bundle-dir", str(cls.root)], cwd=ROOT, capture_output=True, text=True, env=env)
            assert r.returncode == 0, r.stderr

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_manifest_shape_and_signature(self):
        m = json.loads((self.root / "sealed_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(m), set(MANIFEST_KEYS))
        self.assertIs(m["sealed"], True)
        self.assertEqual(sorted(m["units"]), ["audit/cross_subject_audit.json"] + [f"migrations/unit_{k}.json" for k in range(1, 5)])
        body = json.dumps({k: v for k, v in m.items() if k != "signature"}, sort_keys=True,
                          separators=(",", ":")).encode("utf-8")
        self.assertEqual(m["signature"], hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest())
        ok = verify_sealed_manifest(self.root / "sealed_manifest.json", key=SECRET)
        self.assertTrue(ok.ok, ok.reasons)
        self.assertTrue((self.root / "SHA256SUMS.json").exists())

    def test_verify_fails_closed(self):
        mp = self.root / "sealed_manifest.json"
        self.assertFalse(verify_sealed_manifest(mp, key=strong_secret("other")).ok)
        m = json.loads(mp.read_text(encoding="utf-8"))
        m2 = dict(m, sealed=False)
        self.assertIn("manifest_not_sealed", verify_sealed_manifest(m2, bundle_root=self.root, key=SECRET).reasons)
        m3 = dict(m, units=dict(m["units"], **{"migrations/unit_1.json": "0" * 64}))
        r = verify_sealed_manifest(m3, bundle_root=self.root, key=SECRET)
        self.assertIn("manifest_signature_invalid", r.reasons)
        self.assertIn("unit_sha256_mismatch:migrations/unit_1.json", r.reasons)
        env_less = {k: v for k, v in os.environ.items() if k != "MEMBENCH_SEALED_SECRET"}
        old = dict(os.environ)
        try:
            os.environ.clear(); os.environ.update(env_less)
            self.assertFalse(verify_sealed_manifest(mp).ok)  # no key -> fail closed
            os.environ["MEMBENCH_SEALED_SECRET"] = SECRET
            self.assertTrue(verify_sealed_manifest(mp).ok)
        finally:
            os.environ.clear(); os.environ.update(old)

    def test_formal_main_suite_gate(self):
        sp = self.root / "main_suite.json"
        suite = json.loads(sp.read_text(encoding="utf-8"))
        self.assertEqual(check_formal_main_suite(suite, sp, key=SECRET), [])
        with tempfile.TemporaryDirectory() as td:
            demo = G.build_sealed_suite()
            dp = Path(td) / "main.json"
            dp.write_text(json.dumps(demo, ensure_ascii=False), encoding="utf-8")
            reasons = check_formal_main_suite(demo, dp, key=SECRET)
            self.assertIn("main_suite_not_sealed", reasons)
            self.assertIn("sealed_manifest_missing", reasons)
            # a demo suite relabelled sealed but not covered by the manifest
            fake = dict(demo, sealed=True, split="sealed")
            fp = Path(td) / "fake.json"
            fp.write_text(json.dumps(fake, ensure_ascii=False), encoding="utf-8")
            reasons = check_formal_main_suite(fake, fp, manifest_path=self.root / "sealed_manifest.json", key=SECRET)
            self.assertIn("sealed_manifest:suite_sha256_mismatch", reasons)

    def test_migration_units(self):
        main = json.loads((self.root / "main_suite.json").read_text(encoding="utf-8"))
        main_fgs = {q["fact_group_id"] for q in main["questions"]}
        main_attrs = {t["metadata"].get("attribute") for t in main["turns"]}
        seen_fgs, conds = set(), []
        for k in range(1, 5):
            u = json.loads((self.root / f"migrations/unit_{k}.json").read_text(encoding="utf-8"))
            self.assertIs(u["sealed"], True)
            self.assertTrue(u["split"].startswith("sealed"))
            conds.append(u["scenario_condition"])
            fgs = {q["fact_group_id"] for q in u["questions"]}
            self.assertFalse(fgs & main_fgs)
            self.assertFalse(fgs & seen_fgs)
            seen_fgs |= fgs
            self.assertFalse({t["metadata"].get("attribute") for t in u["turns"]} - {None} & (main_attrs - {None}))
            self.assertEqual({q["question_type"] for q in u["questions"]},
                             {"answerable", "partial", "false_premise", "conflict", "boundary"})
            self.assertNotEqual(len({t["subject_id"] for t in u["turns"]} & {t["subject_id"] for t in main["turns"]}), 1)
        self.assertEqual(len(set(conds)), 4)


class TestTemplateFamilies(unittest.TestCase):
    def test_multi_template_variants_are_one_family(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.json"
            p.write_text(json.dumps(SUITE, ensure_ascii=False), encoding="utf-8")
            rep = audit_dataset_file(p)
        # v0.2.2 exact-signature clone check saw ~20 "distinct" groups per stratum here
        for st, n in rep.template_families_by_stratum.items():
            self.assertLess(n, 20, st)
        self.assertFalse(rep.formal_independence_ready)
        self.assertTrue(any("template_families" in w for w in rep.independence_warnings))


if __name__ == "__main__":
    unittest.main()


class TestHelpersForPipeline(unittest.TestCase):
    def test_planned_strata_groups_from_package(self):
        from scoring.bootstrap import planned_strata_groups
        sg = planned_strata_groups(SUITE)
        self.assertEqual(set(sg), set(SUITE["domains"]))
        self.assertTrue(all(len(v) == 20 for v in sg.values()))
        # a group with no answer rows is still planned
        q0 = SUITE["questions"][0]
        self.assertIn(q0["fact_group_id"], sg[q0["stratum_id"]])

    def test_paraphrase_and_sealed_flags(self):
        from harness.dataset_io import is_sealed_suite, paraphrase_qids
        self.assertEqual(len(paraphrase_qids(SUITE)), 30)
        self.assertTrue(is_sealed_suite(SUITE))
        self.assertFalse(is_sealed_suite(G.build_sealed_suite()))
        self.assertFalse(is_sealed_suite(dict(SUITE, sealed="true")))


class TestAuditHandcrafted(unittest.TestCase):
    def _suite(self, q_type, gap):
        turns = [{"turn_id": f"t{i}", "logical_time": f"2026-01-01T{i:02d}:00:00+08:00", "text": f"闲聊{i}",
                  "metadata": {}} for i in range(1, 21)]
        turns[4]["metadata"] = {"fact_op": "set", "attribute": "A", "value": "V", "fact_group_id": "fg",
                                "evidence_group_id": "ev"}
        q = {"qid": "q1", "fact_group_id": "fg", "stratum_id": "s", "subject_id": "u", "question": "A？",
             "question_type": q_type, "required_evidence_groups": ["ev"], "required_facts": [], "cutoff_turn": 5 + gap}
        return {"turns": turns, "questions": [q]}

    def test_window_checked_for_all_types(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.json"
            p.write_text(json.dumps(self._suite("partial", 2), ensure_ascii=False), encoding="utf-8")
            rep = audit_dataset_file(p, recent_window_turns=4)
            self.assertEqual(len(rep.inside_recent_window_all_types_qids), 1)
            self.assertEqual(rep.inside_recent_window_qids, [])  # legacy answerable-only list
            self.assertFalse(rep.formal_independence_ready)
            p.write_text(json.dumps(self._suite("partial", 9), ensure_ascii=False), encoding="utf-8")
            self.assertEqual(audit_dataset_file(p, recent_window_turns=4).inside_recent_window_all_types_qids, [])

    def test_near_duplicate_templates_are_one_family(self):
        from harness.dataset_audit import _template_families
        turns, questions = [], []
        for i in range(2):
            turns.append({"turn_id": f"t{i}", "text": f"记录一下当前的A{i}定为V{i}" + ("。" if i else "！"),
                          "metadata": {"fact_op": "set", "attribute": f"A{i}", "value": f"V{i}", "fact_group_id": f"g{i}",
                                       "evidence_group_id": f"e{i}"}})
        fam = _template_families(turns, questions, {"s": {"g0", "g1"}})
        self.assertEqual(fam, {"s": 1})


class TestDualCIConsistency(unittest.TestCase):
    def test_dual_ci_excluding_point_is_dispute(self):
        base = {"total": 78.0, "A": 80, "B": 80, "C": 80, "D": 60, "E": 80, "C_grounded": 0.8,
                "C_uncertainty": 0.72, "C_boundary": 0.8, "hallucination_rate": 0.01}
        cis = {k: (v, v) for k, v in base.items() if k != "D"}
        cis["A"] = (85, 90)
        x = {"metrics": base, "prereqs": {"d_enabled": True, "coverage": True, "groups": True, "runs": True},
             "audit_a": 0, "audit_c": 0, "infra": 0, "cis": cis}
        from scoring import dual_impl as D
        self.assertEqual(D.d_eligibility(x), "暂待复核（判分争议）")
