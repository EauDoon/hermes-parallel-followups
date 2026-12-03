"""Verify an offline receiver against a saved successful 2.7+ retreat report."""
from rehearsal_decision import file_differences
from rehearsal_inputs import HEX, MAX_FILE, bindings, digest, keys, read_json, require
from rehearsal_observe import compare_images, fleet_hash, inventory_observations, recover
from rehearsal_plan import checksum, steps


def projected_images(record, phases, saved):
    # The only deviation a retreat can retain is its planned new backup slot.
    extras = saved["boundary_differences"]
    require(isinstance(extras, list) and len(extras) <= len(phases) * 2, "invalid-retained-files")
    result = {}
    for label, rows in record["targets"].items():
        phase = phases[label]
        for name, row in rows.items():
            expected = row[phase]
            slot = row["rollback_slot"]
            if phase == "before" and slot and slot not in expected:
                extra = {"label": label, "patch": name, "checkpoint": phase, "file": slot,
                         "expected": None, "observed": row["after"][slot]}
                if extra in extras:
                    expected = {**expected, slot: row["after"][slot]}
            result[label, name] = expected
    require(compare_images(record, result, phases) == extras and saved["strict_boundary_match"] is (not extras),
            "invalid-retained-files")
    require(fleet_hash(record, result) == saved["projected_inventory_sha256"], "retreat-inventory-mismatch")
    return result


def validate(record, saved):
    keys(saved, ("plan_id", "keep_through", "rollback_started", "checkpoint_transitions", "applied_transitions",
                 "state", "restores", "projected_inventory_sha256", "strict_boundary_match", "boundary_differences"))
    require(saved["plan_id"] == record["id"], "retreat-plan-mismatch")
    sites = record["manifest"]["sites"]
    keep, applied = saved["keep_through"], saved["applied_transitions"]
    require(type(keep) is int and 0 <= keep <= sites[-1]["wave"], "wave-outside-plan")
    phases = {s["label"]: "after" if s["wave"] <= keep else "before" for s in sites}
    order = steps(record)
    cutoff = sum(phases[label] == "after" for label, _ in order)
    require(type(saved["checkpoint_transitions"]) is int and saved["checkpoint_transitions"] == cutoff
            and type(applied) is int and cutoff <= applied <= len(order)
            and type(saved["rollback_started"]) is bool, "invalid-retreat-prefix")
    sequence = list(reversed(order[cutoff:applied]))
    require(isinstance(saved["restores"], list) and len(saved["restores"]) == len(sequence) and
            saved["state"] == ("rehearsed" if sequence else "already-at-source-boundary"), "invalid-retreat-sequence")
    final = projected_images(record, phases, saved)
    initial = dict(final)
    empty_hash = digest(b"")
    lengths = {empty_hash: 0}
    for (label, name), proof in zip(sequence, saved["restores"]):
        keys(proof, ("label", "patch", "slot", "bytes", "from_sha256", "restored_sha256"))
        row = record["targets"][label][name]
        slot = row["rollback_slot"]
        require((proof["label"], proof["patch"], proof["slot"]) == (label, name, slot) and
                proof["from_sha256"] == row["after"]["target"] and
                proof["restored_sha256"] == row["before"]["target"] == final[label, name].get(slot) and
                type(proof["bytes"]) is int and 0 <= proof["bytes"] <= MAX_FILE, "invalid-retreat-witness")
        restored, size = proof["restored_sha256"], proof["bytes"]
        require((size > 0 or restored == empty_hash) and lengths.setdefault(restored, size) == size,
                "inconsistent-retreat-witness-length")
        initial[label, name] = row["after"]
    history = recover(record, initial, saved["rollback_started"])
    require(history["state"] != "hold" and history["completed"] == applied, "invalid-retreat-origin")
    return initial, final, sequence


def load_retreat(record, path):
    saved = read_json(path, 128 * 1024)
    return saved, validate(record, saved)


def verify(record, path, specs, expected_id):
    saved, images = load_retreat(record, path)
    return check_receiver(record, saved, images, specs, expected_id)


def check_receiver(record, saved, images, specs, expected_id):
    initial, final, sequence = images
    report_id = checksum(saved)
    base = {"report_id": report_id, "keep_through": saved["keep_through"], "total_restores": len(sequence),
            "projected_inventory_sha256": saved["projected_inventory_sha256"]}
    if expected_id is not None:
        require(HEX.fullmatch(expected_id), "invalid-expected-id")
        if expected_id != report_id:
            return {**base, "state": "hold", "reason": "expected-report-id-mismatch"}
    roots = bindings(specs, record["manifest"]["sites"])
    observed, sizes = inventory_observations(record, roots)
    differences = []
    for (label, name), actual in sorted(observed.items()):
        differences.extend(file_differences(label, name, final[label, name], actual))
    result = {**base, "differences_from_projection": differences, "targets_read": len(sizes)}
    for key, proof in zip(sequence, saved["restores"]):
        if key in sizes and observed[key].get(proof["slot"]) == proof["restored_sha256"]:
            require(sizes[key][proof["slot"]] == proof["bytes"], "retreat-byte-count-mismatch")
    if len(sizes) != len(observed):
        return {**result, "state": "unavailable"}
    result["observed_inventory_sha256"] = fleet_hash(record, observed)
    if not differences:
        return {**result, "state": "verified", "matching_prefix": len(sequence)}
    checkpoint = dict(initial)
    for count, key in enumerate(sequence):
        if observed == checkpoint:
            return {**result, "state": "pending" if count == 0 else "partial", "matching_prefix": count}
        checkpoint[key] = final[key]
    return {**result, "state": "diverged"}
