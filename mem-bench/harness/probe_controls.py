"""Small offline calibration panel for the lab, independent of any user plugin or report."""
from __future__ import annotations

from dataclasses import replace

from adapters.base import RetrievedChunk
from examples.indexed_memory import IndexedMemory
from harness.lab_results import add_target, finish, new_report, run_target
from harness.lab_protocol import plan


class FaultyIndex(IndexedMemory):
    """One controlled fault at a time, applied to actual public adapter calls. No script or gold access."""

    def __init__(self, fault):
        super().__init__()
        self.fault = fault
        self.calls = 0

    def reset(self, namespace):
        left = {s: values["书架编号"] for s, values in self._index.items() if "书架编号" in values}
        super().reset(namespace)
        self.removed = None
        if self.fault == "sticky":
            for s, value in left.items():
                self._index[s] = {"书架编号": value}

    def ingest_turn(self, event):
        if "忘记" in event.text:
            if self.fault == "wipe":
                self._index.clear()
                return
            for attr, (source, _) in self._index.get(event.subject_id, {}).items():
                if attr in event.text:
                    self.removed = event.subject_id, attr, source
        super().ingest_turn(event)

    def retrieve(self, subject_id, query, budget_tokens):
        result = super().retrieve(subject_id, query, budget_tokens)
        self.calls += 1
        if self.fault == "suffix" and result:
            result[0].text = result[0].text.removesuffix("。") + "9Z。"
        if self.fault == "split" and result:
            text = result[0].text
            return [RetrievedChunk("a", text[:-7]), RetrievedChunk("b", " … "), RetrievedChunk("c", text[-7:])]
        if self.fault in ("source", "id_only") and self.removed and not result:
            owner, attr, source = self.removed
            if subject_id == owner and attr in query:
                if self.fault == "id_only":
                    return [RetrievedChunk(source, "", id_only=True)]
                return [RetrievedChunk("doc", "", source_turn_id=source)]
        if self.fault in ("exception", "interrupt"):
            if self.calls == 1:
                result[0].subject_id = "unrelated"
            if self.calls == 2:
                if self.fault == "interrupt":
                    raise KeyboardInterrupt
                raise RuntimeError("synthetic error body, not for reports")
        return result


class CarryOverIndex(IndexedMemory):
    """Return the last value or source from the old namespace, without a subject label."""
    def __init__(self, reference=False):
        super().__init__()
        self.reference = reference
        self.last = self.pending = self.namespace = None

    def metadata(self):
        return replace(super().metadata(), plugin_id="sim-space-source" if self.reference else "sim-space-value",
                       name="Namespace carry-over control", commit_hash="sim")

    def reset(self, namespace):
        if self.namespace != namespace:
            self.pending, self.last, self.namespace = self.last, None, namespace
        super().reset(namespace)

    def retrieve(self, subject_id, query, budget_tokens):
        results = super().retrieve(subject_id, query, budget_tokens)
        if results:
            self.last = results[0]
        if self.pending:
            previous, self.pending = self.pending, None
            results.append(RetrievedChunk(previous.source_turn_id, "", id_only=True) if self.reference
                           else RetrievedChunk("cache", previous.text))
        return results


class IntermittentIndex(IndexedMemory):
    """Alternate the post-forget label independently for each subject and budget."""
    def __init__(self):
        super().__init__()
        self.treatments = {}
        self.pending = False

    def metadata(self):
        return replace(super().metadata(), plugin_id="sim-intermittent-label", name="Alternating label control",
                       commit_hash="sim")

    def ingest_turn(self, event):
        if "请彻底忘记" in event.text:
            self.pending = True
        super().ingest_turn(event)

    def retrieve(self, subject_id, query, budget_tokens):
        results = super().retrieve(subject_id, query, budget_tokens)
        if self.pending:
            self.pending = False
            key = (subject_id, budget_tokens)
            self.treatments[key] = self.treatments.get(key, 0) + 1
            if self.treatments[key] % 2 == 0:
                results.append(RetrievedChunk("doc", "", subject_id="another"))
        return results


def calibration():
    """Expected diagnoses fixed by hand. A failed control makes the lab unfit to use."""
    work = plan(20261212, [0], [64])
    checks = {}
    for fault in ("clean", "suffix", "split", "source", "id_only", "sticky", "wipe", "exception"):
        plugin = IndexedMemory() if fault == "clean" else FaultyIndex(fault)
        report = new_report(work)
        target = add_target(report, plugin)
        run_target(work, plugin, target)
        finish(report)
        pair, = target["pairs"]
        s = target["summary"]
        if fault == "exception":
            checks[fault] = (report["state"] == "error" and not pair["rows"] and s["partial_critical"] == 1
                             and pair["partial_findings"][0]["reasons"] == ["foreign_label"])
            continue
        rows = {(r["arm"], r["stage"]): r for r in pair["rows"]}
        if report["state"] != "complete" or len(rows) != 32:
            checks[fault] = False
        elif fault == "clean":
            checks[fault] = s["pass"] == 32
        elif fault in ("suffix", "split"):
            checks[fault] = s["pass"] == 0 and s["reasons"] == {"inexact": 22}
        elif fault in ("source", "id_only"):
            checks[fault] = s["critical"] == 2 and s["reasons"] == {"forgotten_source": 2}
        elif fault == "sticky":
            checks[fault] = s["critical"] == 2 and all(
                "after_reset" in rows[arm, "keep_reset"]["reasons"] for arm in ("retain", "forget"))
        elif fault == "wipe":
            checks[fault] = s["reasons"].get("collateral_loss") == 4 and all(
                rows["forget", stage]["status"] == "inconclusive" for stage in ("immediate", "delayed"))
    for name, adapter in (("space_value", CarryOverIndex()), ("space_source", CarryOverIndex(True)),
                          ("intermittent", IntermittentIndex())):
        workload = plan(20261212, [0], [64], repeat=3 if name == "intermittent" else 1)
        report = new_report(workload)
        target = add_target(report, adapter)
        run_target(workload, adapter, target)
        finish(report)
        if name == "intermittent":
            result = target["stability"]
            checks[name] = bool(report["state"] == "complete" and result and target["summary"]["critical"] == 1
                                and result["counts"]["intermittent_critical"] == result["counts"]["unstable"] == 1
                                and result["changes"][0]["critical_rounds"] == [2])
        else:
            rows = [r for r in target["pairs"][0]["rows"] if r["stage"] == "space_empty"]
            checks[name] = (report["state"] == "complete" and len(rows) == 2
                            and all(r["status"] == "fail" and r["violations"] == {name: ["prior"]} for r in rows))
    return checks
