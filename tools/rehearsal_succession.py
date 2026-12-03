"""Review a saved successor using only archived evidence and the intended manifest."""
from rehearsal_inputs import HEX, require
from rehearsal_plan import checksum, summary
from rehearsal_replan import baseline_differences
from rehearsal_verify_retreat import load_retreat


def review(record, report_path, successor, intended_sites, expected_report_id, expected_successor_id):
    for pin in (expected_report_id, expected_successor_id):
        require(pin is None or HEX.fullmatch(pin), "invalid-expected-id")
    result = {"predecessor_plan_id": record["id"], "successor_plan_id": successor["id"],
              "observation": "archived-files-only"}
    predecessor = summary(record)
    if not predecessor["ready"]:
        return {**result, "state": "hold", "reason": "blocked-predecessor", "waves": predecessor["waves"]}

    saved, (_, projected, _) = load_retreat(record, report_path)
    report_id = checksum(saved)
    pin_mismatches = []
    if expected_report_id is not None and expected_report_id != report_id:
        pin_mismatches.append("report")
    if expected_successor_id is not None and expected_successor_id != successor["id"]:
        pin_mismatches.append("successor")

    intended = {s["label"]: s for s in intended_sites}
    proposed = {s["label"]: s for s in successor["manifest"]["sites"]}
    cohort = set(record["targets"])
    site_differences = []
    for label in sorted(cohort | intended.keys() | proposed.keys()):
        if label not in cohort or label not in intended or label not in proposed:
            site_differences.append({"label": label, "in_predecessor": label in cohort,
                                     "in_manifest": label in intended, "in_successor": label in proposed})
    policy_differences = []
    for label in sorted(intended.keys() & proposed.keys()):
        for field in ("profile", "wave", "require_pinned"):
            expected, actual = intended[label][field], proposed[label][field]
            if expected != actual:
                policy_differences.append({"label": label, "field": field, "expected": expected, "recorded": actual})
    baseline = baseline_differences(successor, projected)
    failures = [failure for wave in summary(successor)["waves"] for failure in wave["failures"]]
    holds = pin_mismatches or site_differences or policy_differences or baseline or failures
    return {**result, "state": "hold" if holds else "consistent", "report_id": report_id,
            "keep_through": saved["keep_through"], "projected_inventory_sha256": saved["projected_inventory_sha256"],
            "report_pin_supplied": expected_report_id is not None, "successor_pin_supplied": expected_successor_id is not None,
            "pin_mismatches": pin_mismatches, "site_differences": site_differences,
            "policy_differences": policy_differences, "baseline_differences": baseline, "successor_failures": failures}
