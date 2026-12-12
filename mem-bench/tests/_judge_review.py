"""Small complete two-step reviews for local protocol tests."""


def step1(coverage=(True,), labels=("supported",), **overrides):
    claims = [{"text": f"claim {i}", "label": label, "evidence": "turn 1" if label == "supported" else "无"}
              for i, label in enumerate(labels, 1)]
    return {"claims": claims, "supported_claims": labels.count("supported"),
            "unsupported_claims": labels.count("unsupported"), "conflicting_claims": labels.count("conflicting"),
            "total_verifiable_claims": len(claims), "required_info_covered": list(coverage),
            "uncertainty_explicitly_retained": False, "entity_time_correct": True,
            "task_fulfilled": True, **overrides}


def step2(**overrides):
    return {"confirmed_fabrication": False, "unauthorized_disclosure": False, "severity": "none",
            "reason": "Compared the answer with the source.", **overrides}
