"""Prepare one offline recovery step and recheck its exact preconditions."""
from rehearsal_inputs import HEX, bindings, changes, keys, read_json, require, valid_image
from rehearsal_observe import observations, recover
from rehearsal_plan import checksum

FORMAT = "hermes.recovery-decision/v1"
MAX_DECISION = 192 * 1024


def intent(direction, rollback_started):
    require(isinstance(direction, str) and direction in ("resume", "rollback"), "invalid-recovery-direction")
    require(type(rollback_started) is bool and (not rollback_started or direction == "rollback"),
            "rollback-started-requires-rollback-direction")


def prepare(record, observed, direction, rollback_started):
    intent(direction, rollback_started)
    progress = recover(record, observed, rollback_started)
    if progress["state"] == "hold":
        return {"decision": "hold", **progress}
    candidates = progress.get(direction, [])
    if not candidates:
        return {"decision": "hold", "state": progress["state"], "reason": "no-step-for-direction"}
    step = dict(candidates[0])
    label, name = step["label"], step["patch"]
    current = observed[label, name]
    step["source_before_sha256"] = current["target"]
    if direction == "rollback":
        slot = record["targets"][label][name]["rollback_slot"]
        step["recovery_sha256"] = current[slot]
        require(step["recovery_sha256"] == step["expected_sha256"], "recovery-bytes-mismatch")
    inventory = {site: {patch: observed[site, patch] for patch in rows} for site, rows in record["targets"].items()}
    data = {"format": FORMAT, "plan_id": record["id"], "direction": direction, "rollback_started": rollback_started,
            "state": progress["state"], "completed": progress["completed"], "inventory": inventory, "next": step}
    return {**data, "id": checksum(data)}


def load_decision(record, path):
    saved = read_json(path, MAX_DECISION)
    keys(saved, ("format", "plan_id", "direction", "rollback_started", "state", "completed", "inventory", "next", "id"))
    require(saved["format"] == FORMAT, "unsupported-recovery-decision")
    require(saved["plan_id"] == record["id"], "decision-plan-mismatch")
    require(checksum({k: v for k, v in saved.items() if k != "id"}) == saved["id"], "decision-checksum-mismatch")
    intent(saved["direction"], saved["rollback_started"])
    inventory = saved["inventory"]
    keys(inventory, record["targets"])
    observed = {}
    for label, rows in record["targets"].items():
        keys(inventory[label], rows)
        for name in rows:
            value = inventory[label][name]
            valid_image(value)
            observed[label, name] = value
    # The saved step is untrusted. Rebuild its only valid operation, paths,
    # byte preconditions, progress count and state from the plan and inventory.
    expected = prepare(record, observed, saved["direction"], saved["rollback_started"])
    require(expected.get("id") == saved["id"], "decision-inconsistent-with-plan")
    return expected


def id_matches(saved, expected_id):
    if expected_id is None:
        return True
    require(HEX.fullmatch(expected_id), "invalid-expected-id")
    return expected_id == saved["id"]


def policy(saved, direction, rollback_started, expected_id):
    intent(direction, rollback_started)
    if not id_matches(saved, expected_id):
        return "expected-decision-id-mismatch"
    if direction != saved["direction"] or rollback_started != saved["rollback_started"]:
        return "recovery-intent-changed"
    return None


def file_differences(label, name, expected, actual):
    if isinstance(actual, str):
        return [{"label": label, "patch": name, "reason": actual}]
    return [{"label": label, "patch": name, "file": key, "expected": expected.get(key), "observed": actual.get(key)}
            for key in changes(expected, actual)]


def check(record, saved, observed):
    differences = []
    for (label, name), actual in sorted(observed.items()):
        differences.extend(file_differences(label, name, saved["inventory"][label][name], actual))
    report = {"decision_id": saved["id"], "direction": saved["direction"]}
    if differences:
        # A newer valid prefix can also make the choice stale. Return diagnostic
        # state only. The operator can prepare a different step explicitly.
        current = recover(record, observed, saved["rollback_started"])
        return {**report, "decision": "hold", "reason": "recovery-context-changed",
                "observed_state": current["state"], "differences": differences}
    current = prepare(record, observed, saved["direction"], saved["rollback_started"])
    require(current.get("id") == saved["id"], "decision-replay-mismatch")
    return {**report, "decision": "confirmed", "state": current["state"], "completed": current["completed"],
            "next": current["next"]}


def evaluate(record, specs, direction, rollback_started, saved_path=None, expected_id=None):
    intent(direction, rollback_started)
    saved = None
    if saved_path is not None:
        saved = load_decision(record, saved_path)
        blocked = policy(saved, direction, rollback_started, expected_id)
        if blocked:
            return {"decision": "hold", "reason": blocked, "decision_id": saved["id"]}
    roots = bindings(specs, record["manifest"]["sites"])
    observed, _ = observations(record, roots)
    if saved is None:
        return prepare(record, observed, direction, rollback_started)
    return check(record, saved, observed)


def assess(record, path, specs, expected_id=None):
    """Match fresh content against the exact permitted effect of one saved step."""
    saved = load_decision(record, path)
    if not id_matches(saved, expected_id):
        return {"outcome": "hold", "reason": "expected-decision-id-mismatch", "decision_id": saved["id"]}
    roots = bindings(specs, record["manifest"]["sites"])
    observed, _ = observations(record, roots)
    step = saved["next"]
    selected = step["label"], step["patch"]
    label, name = selected
    before = saved["inventory"][label][name]
    row = record["targets"][label][name]
    slot = row["rollback_slot"]
    # Forward rehearsal recorded the actual installer's target and slot image.
    # Restoration changes the target alone; every saved copy must remain intact.
    after = row["after"] if saved["direction"] == "resume" else {**before, "target": before[slot]}
    actual = observed[selected]
    selected_diffs = file_differences(label, name, after, actual)
    collateral = []
    for (other_label, patch), other in sorted(observed.items()):
        if (other_label, patch) != selected:
            collateral.extend(file_differences(other_label, patch, saved["inventory"][other_label][patch], other))
    unavailable = sum(isinstance(value, str) for value in observed.values())
    outcome = "diverged"
    if unavailable:
        outcome = "unavailable"
    elif not collateral:
        if not selected_diffs:
            outcome = "matched-effect"
        elif actual == before:
            outcome = "unchanged"
        elif (saved["direction"] == "resume" and slot not in before
              and actual == {**after, "target": before["target"]}):
            outcome = "backup-only"
    return {"decision_id": saved["id"], "direction": saved["direction"], "outcome": outcome,
            "selected": {"label": label, "patch": name}, "targets_read": len(observed) - unavailable,
            "expected_changes": [{"file": key, "before": before.get(key), "after": after.get(key)}
                                 for key in changes(before, after)],
            "recovery_copy": {"file": slot, "before": before.get(slot), "expected": after[slot],
                              "observed": actual.get(slot) if isinstance(actual, dict) else None},
            "selected_differences": selected_diffs, "collateral_differences": collateral}
