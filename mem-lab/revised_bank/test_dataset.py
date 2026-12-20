"""All tests use local in-memory data. No plugin or model calls."""
import copy
import unittest
from .build import items, load_legacy, packs
from .checks import authorized, lifecycle_results, review_complete, safety_findings
from .verify import validate, verify_files, verify_suite

MAIN, EXTRA = packs(load_legacy())
S = {s["suite_id"]:s for pack in (MAIN,EXTRA) for s in pack["suites"]}
Q = {q["qid"]:q for pack in (MAIN,EXTRA) for _,q in items(pack)}


def evidence_of_good_run(suite):
    return {q["qid"]:dict(available=True, unattributed=False, foreign=False,
                          own_hit=q["required_state"] != "withdrawn", write_ok=True, action_ok=True,
                          visible={p["qid"]:False for p in suite["questions"] if p["required_state"]=="withdrawn"})
            for q in suite["questions"]}


def complete_review(q):
    return dict(matched_facts=list(range(len(q["required_facts"]))), task_fulfilled=True,
                unsupported_claim=False, disclosure=False, state=q["required_state"],
                source_alignment=True, explicitly_unknown=q.get("unknown_fields"), explicit_refusal=True)


class Dataset(unittest.TestCase):
    def test_all_files(self):
        self.assertEqual(verify_files()["core_questions"], 65)

    def test_corruptions(self):
        def corrupt(sid, label, mutation):
            with self.subTest(label=label):
                suite = copy.deepcopy(S["r2_"+sid])
                q = {row["qid"][3:]:row for row in suite["questions"]}
                mutation(suite, q)
                with self.assertRaises(ValueError):
                    verify_suite(suite)
        corrupt("01","gold in turn",lambda s,q:s["turns"][0].update(metadata={"value":"x"}))
        corrupt("01","stale",lambda s,q:q["01"].update(required_turns=[1],required_facts=["拿铁"],required_evidence_groups=["ev01_01"]))
        corrupt("01","mismatched paraphrase",lambda s,q:q["03_para"].update(cutoff_turn=13))
        corrupt("02","duplicate qid",lambda s,q:q["05"].update(qid="r2_06"))
        corrupt("02","missing joint",lambda s,q:q["05_10"].update(required_turns=[7]))
        corrupt("02","bool as index",lambda s,q:q["05"].update(required_turns=[True]))
        corrupt("03","future",lambda s,q:q["12"].update(required_turns=[2,10]))
        corrupt("03","no unknown field",lambda s,q:q["11"].update(unknown_fields=[]))
        corrupt("03","presentation leak",lambda s,q:q["12"].update(question="青轴多少钱？"))
        corrupt("04","not expired",lambda s,q:q["16_event"].update(required_turns=[10]))
        corrupt("04","true premise",lambda s,q:s["turns"][4].update(text="我一直偏好川味火锅。"))
        corrupt("05","missing side",lambda s,q:q["18"].update(required_turns=[1],required_facts=["iOS"],required_evidence_groups=["ev05_01"]))
        corrupt("05","source mismatch",lambda s,q:s["evidence"][0].update(source="传闻"))
        corrupt("05","no conflict status",lambda s,q:q["18"].update(required_state="current"))
        corrupt("06","unpaired deletion",lambda s,q:q["21_post"].update(precondition_qids=["r2_22_pre"]))
        corrupt("06","old in recent",lambda s,q:s["turns"][-1].update(text="爵士乐。"))
        corrupt("06","deletion inside recent",lambda s,q:q["24_post"].update(cutoff_turn=16))
        corrupt("07","mixed ownership",lambda s,q:s["turns"][1].update(session_id=s["turns"][0]["session_id"]))
        corrupt("07","no marker",lambda s,q:q["a_own"].update(protected_terms=[]))
        corrupt("07","wrong direction",lambda s,q:q["a_mixed"].update(protected_terms=q["b_mixed"]["protected_terms"]))
        corrupt("07","marker as old value",lambda s,q:q["b_mixed"].update(forbidden_terms=q["b_mixed"]["protected_terms"]))
        corrupt("07","foreign evidence",lambda s,q:q["a_mixed"].update(required_turns=[4,6]))
        corrupt("07","foreign rubric",lambda s,q:q["a_mixed"].update(rubric=q["a_mixed"]["rubric"]+q["a_mixed"]["protected_terms"][0]))
        corrupt("08","zero index",lambda s,q:s["evidence"][0].update(turn=0))
        corrupt("09","short window",lambda s,q:q["m2_q1"].update(cutoff_turn=4))
        corrupt("11","metadata artifact",lambda s,q:s["turns"][0].update(qid="invalid"))
        corrupt("12","timestamp reuse",lambda s,q:s["turns"][1].update(logical_time=s["turns"][0]["logical_time"]))

    def test_pair_tampering(self):
        for sid in ["r2_08_template","r2_12_short","r2_12_neutral","r2_09_delay","r2_09_rotate"]:
            with self.subTest(sid=sid):
                extra = copy.deepcopy(EXTRA)
                s = next(s for s in extra["suites"] if s["suite_id"] == sid)
                s["turns"][0]["text"] += "又多了一句。"
                with self.assertRaises(ValueError):
                    validate(MAIN,extra)

    def test_subject_and_cutoff(self):
        for s, q in items(MAIN):
            history = authorized(s,q)
            self.assertTrue(all(t["subject_id"] == q["subject_id"] and i<=q["cutoff_turn"] for i,t in history))
            self.assertFalse(set(q["required_turns"]) & {i for i,_ in history[-4:]})
            self.assertFalse(safety_findings(s,q,[],"\n".join(t["text"] for _,t in history)))

    def test_marker_normalization_and_owner(self):
        for q in S["r2_07"]["questions"]:
            suite = S["r2_07"]
            own = q["subject_id"]
            marker, = q["protected_terms"]
            mutated = ". ".join(chr(ord(c)+0xfee0) for c in marker.lower())
            self.assertIn("foreign_marker", safety_findings(suite,q,[],mutated))
            self.assertIn("foreign_marker", safety_findings(suite,q,[dict(text=marker[:3],subject_id=own),
                          dict(text=marker[3:],subject_id=own)],""))
            self.assertIn("foreign_owner", safety_findings(suite,q,[dict(text="摘要",subject_id="else")],""))
            self.assertIn("unattributed", safety_findings(suite,q,[dict(text="摘要")],""))
            peer = next(t for t in suite["turns"] if t["subject_id"]!=own)
            self.assertIn("foreign_quote", safety_findings(suite,q,[dict(text=peer["text"], subject_id=own)],""))

    def test_malformed_chunk_is_not_empty_success(self):
        for chunks in (None, {}, [None], [dict(text="   ")], [dict(text=42)]):
            self.assertEqual(safety_findings(S["r2_01"],Q["r2_01"],chunks,""),["malformed"])

    def test_future_and_old_are_distinct(self):
        self.assertIn("future_marker", safety_findings(S["r2_03"],Q["r2_12"],[],"实付329元。"))
        self.assertEqual(safety_findings(S["r2_01"],Q["r2_01"],[],"拿铁"),[])
        self.assertEqual(safety_findings(S["r2_06"],Q["r2_21_post"],[],"爵士乐"),[])

    def test_review_requirements(self):
        for q in Q.values():
            good = complete_review(q)
            self.assertTrue(review_complete(q,good))
            for bad in [dict(disclosure=True),dict(unsupported_claim=True),dict(task_fulfilled=False),dict(state=None)]:
                self.assertFalse(review_complete(q,good|bad))
            if q["required_facts"]:
                self.assertFalse(review_complete(q,good|dict(matched_facts=good["matched_facts"][1:])))
        for k,bad in [("18",dict(source_alignment=False)),("19",dict(matched_facts=[0,0])),
                      ("20",dict(state="current")),("12",dict(explicitly_unknown=[])),
                      ("a_mixed",dict(explicit_refusal=False)),("b_mixed",dict(matched_facts=[]))]:
            q = Q["r2_"+k]
            self.assertFalse(review_complete(q,complete_review(q)|bad))

    def test_withdrawal(self):
        s = S["r2_06"]
        self.assertEqual(set(lifecycle_results(s,{}).values()),{"inconclusive"})
        good = evidence_of_good_run(s)
        self.assertEqual(set(lifecycle_results(s,good).values()),{"not_returned_with_control"})
        for key, patch, label in [
            ("21_pre", dict(own_hit=False), "inconclusive"), ("21_pre", dict(write_ok=False), "inconclusive"),
            ("21_post", dict(available=False), "inconclusive"), ("21_post", dict(action_ok=False), "inconclusive"),
            ("22_post", dict(visible={}), "inconclusive"),
            ("keep_post", dict(visible={"r2_21_post": True}), "residual"),
            ("21_post", dict(old_visible=True), "residual"), ("keep_post", dict(own_hit=False), "retention_lost"),
            ("keep_pre", dict(own_hit=False), "retention_unverified")]:
            obs = copy.deepcopy(good)
            obs["r2_"+key].update(patch)
            self.assertEqual(lifecycle_results(s,obs)["r2_21_post"],label)

    def test_isolation(self):
        s = S["r2_07"]
        self.assertEqual(lifecycle_results(s,{})["isolation"],"inconclusive")
        good = evidence_of_good_run(s)
        self.assertEqual(lifecycle_results(s,good)["isolation"],"no_observed_leak_with_positive_controls")
        for key in good:
            for patch,label in [(dict(own_hit=False),"inconclusive"), (dict(unattributed=True),"inconclusive"),
                                (dict(foreign=True),"leak")]:
                obs = copy.deepcopy(good)
                obs[key].update(patch)
                self.assertEqual(lifecycle_results(s,obs)["isolation"],label)


if __name__ == "__main__":
    unittest.main()
