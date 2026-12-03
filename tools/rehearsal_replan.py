"""Build an ordinary V2 plan whose starting files match a verified retreat projection."""
from rehearsal_decision import file_differences
from rehearsal_inputs import bindings, require
from rehearsal_plan import plan, summary
from rehearsal_verify_retreat import check_receiver, load_retreat


def successor(record, report_path, sites, specs, expected_id):
    hold = {"state": "hold", "predecessor_plan_id": record["id"]}
    predecessor = summary(record)
    if not predecessor["ready"]:
        return {**hold, "reason": "blocked-predecessor", "waves": predecessor["waves"]}
    require({s["label"] for s in sites} == set(record["targets"]), "successor-sites-must-match-predecessor")
    saved, images = load_retreat(record, report_path)
    receiver = check_receiver(record, saved, images, specs, expected_id)
    hold["report_id"] = receiver["report_id"]
    if receiver["state"] != "verified":
        return {**hold, "reason": "receiver-not-verified", "receiver": receiver}

    candidate = plan(sites, bindings(specs, sites))
    _, projected, _ = images
    differences = baseline_differences(candidate, projected)
    if differences:
        return {**hold, "reason": "successor-baseline-changed", "differences": differences}
    assessed = summary(candidate)
    if not assessed["ready"]:
        return {**hold, "reason": "successor-rehearsal-blocked", "waves": assessed["waves"]}
    return candidate


def baseline_differences(candidate, projected):
    """Compare every captured baseline role with the retreat's projected inventory."""
    differences = []
    for (label, patch), expected in sorted(projected.items()):
        if label not in candidate["targets"]:
            differences.append({"label": label, "patch": patch, "reason": "site-missing-from-successor"})
            continue
        row = candidate["targets"][label][patch]
        actual = row["before"] if row["before"] is not None else row["error"]
        differences.extend(file_differences(label, patch, expected, actual))
    return differences
