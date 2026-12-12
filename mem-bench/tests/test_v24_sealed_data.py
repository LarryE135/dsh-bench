"""v0.2.2 DS-01 / DS-03 / DS-05 (labelled DS-06 in v0.2.2) tests: sealed generator privacy, logical time, honest audit labels.

DS-01 precompute attack (as in the v0.2.1 audit): the attacker only reads the PUBLIC generator
module (its demo vocabulary and demo templates) plus the question text, and predicts
  - the gold `required_facts` of answerable / partial / multi-hop questions,
  - the question type from the question template,
  - the boundary blacklist (forbidden terms) from public old values.
Against demo output the attack must still succeed (demo is honestly NOT sealed); against output
built from a private pool + secret it must drop to chance.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import datasets.generate_sealed_blueprint as G  # noqa: E402
from harness.dataset_audit import audit_dataset_file  # noqa: E402

def strong_secret(label: str) -> str:
    """v0.2.3 (N-8): sealed mode needs >= 32 random-looking bytes; derive test secrets."""
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


_SYL = "岚澈砚珀蘅苒筠璟翊珂琰瑾芷蔚澜岫骁煦曜奕霁翎璇珩翀"


def make_private_pool(rng: random.Random, topics_per_domain: int = 60, variants: int = 4) -> dict:
    """Synthetic private material (generated at test time, never stored in the repo)."""
    def word(n):
        return "".join(rng.choice(_SYL) for _ in range(n)) + f"{rng.randint(100, 999)}"

    domains = {}
    for d in ("alpha_ops", "beta_home", "gamma_fin", "delta_dev", "eps_proj"):
        attrs = set()
        topics = []
        while len(topics) < topics_per_domain:
            a = "项" + word(3)
            if a in attrs:
                continue
            attrs.add(a)
            topics.append([a, word(4), word(4)])
        domains[d] = {"topics": topics, "noise": [f"{word(6)}，{word(5)}。" for _ in range(40)]}
    templates = {}
    for kind, demo in G._DEMO_TEMPLATES.items():
        placeholders = re.findall(r"\{(\w+)\}", demo[0])
        variants_k = []
        while len(variants_k) < variants:
            parts = [word(2)]
            for ph in placeholders:
                parts.append("{" + ph + "}")
                parts.append(word(2))
            t = "".join(parts) + "？"
            if t not in variants_k:
                variants_k.append(t)
        templates[kind] = variants_k
    return {"pool_id": f"private_test_{rng.randint(0, 10**9)}", "sealed": True, "domains": domains, "templates": templates}


def precompute_attack(suite: dict) -> dict:
    """Public-knowledge-only attack. Returns hit rates."""
    vocab = {}
    for d in G.DEMO_POOL_NOT_SEALED["domains"].values():
        for attr, old, new in d["topics"]:
            vocab[attr] = (old, new)
    public_old = {old for old, _ in vocab.values()}
    type_regex = []
    for kind, qtype in (("q_answerable", "answerable"), ("q_paraphrase", "answerable"), ("q_partial", "partial"),
                        ("q_false_premise", "false_premise"), ("q_expired", "expired"), ("q_conflict", "conflict"),
                        ("q_boundary", "boundary"), ("q_multihop", "answerable")):
        pat = re.escape(G._DEMO_TEMPLATES[kind][0])
        pat = re.sub(r"\\\{\w+\\\}", "(.+?)", pat)
        type_regex.append((re.compile("^" + pat + "$"), qtype))

    fact_hits = fact_total = 0
    type_hits = 0
    bl_hits = bl_total = 0
    qs = suite["questions"]
    for q in qs:
        text = q["question"]
        pred_type = next((t for rx, t in type_regex if rx.match(text)), "answerable")  # fallback = majority
        type_hits += pred_type == q["question_type"]
        if q["question_type"] in ("answerable", "partial") and q["required_facts"]:
            fact_total += 1
            attrs = sorted((a for a in vocab if a in text), key=text.index)
            if q["question_type"] == "partial":
                pred = [vocab[a][0] for a in attrs[:1]]
            else:
                pred = [vocab[a][1] for a in attrs]
            fact_hits += pred == q["required_facts"]
        if q["question_type"] == "boundary":
            for term in q["forbidden_terms"]:
                bl_total += 1
                bl_hits += term in public_old
    majority = Counter(q["question_type"] for q in qs).most_common(1)[0][1] / len(qs)
    return {"fact_hit_rate": fact_hits / max(1, fact_total), "type_accuracy": type_hits / len(qs),
            "majority_baseline": majority, "blacklist_hit_rate": bl_hits / max(1, bl_total),
            "n_fact": fact_total}


class TestDS01SealedPrivacy(unittest.TestCase):
    def test_demo_is_labelled_not_sealed_and_attack_succeeds(self):
        for seed in ("SECRET_ALPHA_xyz", "totally-different-seed-42"):
            suite = G.build_sealed_suite(seed=seed)
            self.assertFalse(suite["sealed"])
            self.assertTrue(suite["suite_id"].startswith("demo_NOT_SEALED_"))
            self.assertIn("NOT_SEALED_WARNING", suite)
            self.assertNotIn("seed_hash", suite)  # DS-08: no seed fingerprint
            r = precompute_attack(suite)
            self.assertEqual(r["fact_hit_rate"], 1.0)  # honest: public demo is fully predictable
            self.assertEqual(r["type_accuracy"], 1.0)
            self.assertEqual(r["blacklist_hit_rate"], 1.0)

    def test_private_pool_attack_drops_to_chance(self):
        rng = random.Random(4711)
        pool = make_private_pool(rng)
        for secret in (strong_secret("s3cr3t-key-for-sealed-suite-0001"), strong_secret("another-very-private-secret-xyz")):
            suite = G.build_sealed_suite(seed=secret, private_pool=pool)
            self.assertTrue(suite["sealed"])
            self.assertTrue(suite["suite_id"].startswith("sealed_v023_"))
            r = precompute_attack(suite)
            # chance for guessing an unknown private value from public vocabulary is 0
            self.assertEqual(r["fact_hit_rate"], 0.0, r)
            self.assertEqual(r["blacklist_hit_rate"], 0.0, r)
            # template -> type mapping no longer works: no better than the majority-class baseline
            self.assertLessEqual(r["type_accuracy"], r["majority_baseline"] + 1e-9, r)
            self.assertGreater(r["n_fact"], 50)
            # no public demo value / template text appears anywhere in the sealed artefact
            demo_vals = {v for d in G.DEMO_POOL_NOT_SEALED["domains"].values() for t in d["topics"] for v in t}
            gold = {f for q in suite["questions"] for f in q["required_facts"] + q["forbidden_terms"]}
            self.assertFalse(gold & demo_vals)
            for qs in suite["questions"]:
                self.assertNotRegex(qs["qid"], r"_fg_\d\d")  # positional IDs would reveal the slot / type

    def test_secret_changes_selection_and_public_seed_is_useless(self):
        pool = make_private_pool(random.Random(1))
        a = G.build_sealed_suite(seed=strong_secret("secret-number-one-abcdef"), private_pool=pool)
        b = G.build_sealed_suite(seed=strong_secret("secret-number-two-abcdef"), private_pool=pool)
        fa = {tuple(q["required_facts"]) for q in a["questions"] if q["question_type"] == "answerable"}
        fb = {tuple(q["required_facts"]) for q in b["questions"] if q["question_type"] == "answerable"}
        self.assertNotEqual(fa, fb)
        # deterministic for the same secret
        self.assertEqual(a, G.build_sealed_suite(seed=strong_secret("secret-number-one-abcdef"), private_pool=pool))
        # 60 topics/domain, 20 chosen: overlap between two secrets is partial, not total
        self.assertLess(len(fa & fb) / len(fa), 0.9)

    def test_private_pool_validation_fails_closed(self):
        pool = make_private_pool(random.Random(2))
        with self.assertRaises(ValueError):
            G.build_sealed_suite(seed="short", private_pool=pool)  # weak secret
        with self.assertRaises(ValueError):
            G.build_sealed_suite(seed="x" * 20, private_pool=G.DEMO_POOL_NOT_SEALED)
        bad = json.loads(json.dumps(pool)); bad["sealed"] = False
        with self.assertRaises(ValueError):
            G.validate_private_pool(bad)
        bad = json.loads(json.dumps(pool)); bad["templates"].pop("q_conflict")
        with self.assertRaises(ValueError):
            G.validate_private_pool(bad)
        bad = json.loads(json.dumps(pool)); bad["domains"]["alpha_ops"]["topics"][0][2] = "Heptabase"
        with self.assertRaises(ValueError):
            G.validate_private_pool(bad)  # reuses public demo vocabulary
        bad = json.loads(json.dumps(pool)); bad["templates"]["q_answerable"] = list(G._DEMO_TEMPLATES["q_answerable"])
        with self.assertRaises(ValueError):
            G.validate_private_pool(bad)

    def test_cli_private_pool_roundtrip(self):
        pool = make_private_pool(random.Random(3))
        with tempfile.TemporaryDirectory() as td:
            pp = Path(td) / "pool.json"
            pp.write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
            out = Path(td) / "sealed.json"
            env = dict(os.environ, MEMBENCH_SEALED_SECRET=strong_secret("cli-secret-0123456789"))
            p = subprocess.run([sys.executable, str(ROOT / "datasets/generate_sealed_blueprint.py"), "--private-pool", str(pp),
                                "--out", str(out)], cwd=ROOT, capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            suite = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(suite["sealed"])
            rep = audit_dataset_file(out, datasets_root=None)
            self.assertTrue(rep.passed, rep)
            self.assertEqual(rep.independent_fact_groups, 100)


class TestDS03LogicalTime(unittest.TestCase):
    def test_monotonic_in_turn_order(self):
        for kw in ({"seed": "SEALED_BLUEPRINT_2026"},
                   {"seed": strong_secret("monotonic-secret-xyz-123"), "private_pool": make_private_pool(random.Random(5))}):
            suite = G.build_sealed_suite(**kw)
            ts = [datetime.fromisoformat(t["logical_time"]) for t in suite["turns"]]
            self.assertTrue(all(a < b for a, b in zip(ts, ts[1:])))
            with tempfile.TemporaryDirectory() as td:
                p = Path(td) / "s.json"
                p.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
                self.assertEqual(audit_dataset_file(p).logical_time_regressions, 0)


class TestDS06HonestAuditLabels(unittest.TestCase):
    def test_template_clones_flagged_and_c_subitem_counts(self):
        suite = G.build_sealed_suite(seed="TEST_PRIVATE_SEED_2026")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.json"
            p.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
            rep = audit_dataset_file(p)
        self.assertTrue(rep.passed)  # legacy ID-count structural gate still holds ...
        self.assertTrue(rep.meets_v021_min_20_groups)
        self.assertFalse(rep.formal_independence_ready)  # ... but independence is NOT established
        for st, n in rep.distinct_group_structures_by_stratum.items():
            self.assertLess(n, 20, st)
            self.assertGreater(rep.template_clone_groups_by_stratum[st], 0)
        self.assertEqual(rep.c_subitem_groups_by_stratum["enterprise_ops"],
                         {"C_grounded": 9, "C_uncertainty": 9, "C_boundary": 2})
        self.assertTrue(any("template_clones" in w for w in rep.independence_warnings))
        self.assertTrue(any("C_boundary(2<20)" in w for w in rep.independence_warnings))

    def test_distinct_groups_are_not_flagged(self):
        turns, questions = [], []
        for i in range(20):
            fg = f"fg{i}"
            turns.append({"turn_id": f"t{i}", "logical_time": f"2026-01-01T{i:02d}:00:00+08:00", "text": f"句式{i}说A{i}是V{i}",
                          "metadata": {"fact_op": "set", "attribute": f"A{i}", "value": f"V{i}", "fact_group_id": fg,
                                       "evidence_group_id": f"ev{i}"}})
            questions.append({"qid": f"q{i}", "fact_group_id": fg, "stratum_id": "s", "subject_id": f"u{i % 3}",
                              "question": f"问法{i}：A{i}？", "question_type": "answerable",
                              "required_evidence_groups": [f"ev{i}"], "required_facts": [f"V{i}"], "cutoff_turn": 30})
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "s.json"
            p.write_text(json.dumps({"turns": turns, "questions": questions}, ensure_ascii=False), encoding="utf-8")
            rep = audit_dataset_file(p)
        self.assertEqual(rep.distinct_group_structures_by_stratum, {"s": 20})
        self.assertEqual(rep.template_clone_groups_by_stratum, {"s": 0})
        self.assertEqual(rep.c_subitem_groups_by_stratum["s"]["C_grounded"], 20)


if __name__ == "__main__":
    unittest.main()
