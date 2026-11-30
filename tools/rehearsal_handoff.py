"""Package and review portable wave evidence without applying a deployment."""
from rehearsal_inputs import HEX, changes, keys, read_json, require
from rehearsal_observe import observations
from rehearsal_plan import checksum
from rehearsal_wave import attest_wave, boundary_phases, boundary_receipt, wave_sites

FORMAT = "hermes.wave-handoff/v1"
MAX_EVIDENCE = 128 * 1024


def expected_inventory(record, wave):
    phases = boundary_phases(record, wave, "after")
    return {label: {name: row[phases[label]] for name, row in record["targets"][label].items()}
            for label in phases}


def unpack_receipt(record, source, wave):
    """Accept the portable receipt or successful CLI outputs from rehearsal 2.1+."""
    require(isinstance(source, dict), "invalid-receipt-input")
    if source.get("format") == "hermes.wave-attestation/v1":
        return source
    from_wave = "state" in source
    if from_wave:
        fields = {"plan_id", "wave", "members", "state", "eligible", "volumes", "attestation"}
        if "reserve_met" in source:
            fields.add("reserve_met")
            require(type(source["reserve_met"]) is bool, "invalid-wave-report")
        keys(source, fields)
        require(source["state"] == "complete" and source["eligible"] == [] and
                type(source["wave"]) is int and source["wave"] == wave and
                source["members"] == wave_sites(record, wave) and source["plan_id"] == record["id"] and
                isinstance(source["volumes"], list) and len(source["volumes"]) <= 24, "invalid-wave-report")
        source = source["attestation"]
    fields = {"through_wave", "targets_checked", "checkpoints", "attestation", "differences", "receipt"}
    if not from_wave:
        fields.add("plan_id")
    keys(source, fields)
    require(source.get("plan_id", record["id"]) == record["id"] and
            type(source["through_wave"]) is int and source["through_wave"] == wave and
            source["attestation"] == "passed" and source["differences"] == [] and
            type(source["targets_checked"]) is int and
            source["targets_checked"] == sum(len(rows) for rows in record["targets"].values()) and
            source["checkpoints"] == boundary_phases(record, wave, "after"), "invalid-attestation-report")
    return source["receipt"]


def checked_receipt(record, receipt, wave):
    keys(receipt, ("format", "plan_id", "through_wave", "inventory_sha256", "id"))
    require(receipt["format"] == "hermes.wave-attestation/v1", "unsupported-receipt")
    require(receipt["plan_id"] == record["id"], "receipt-plan-mismatch")
    require(type(receipt["through_wave"]) is int and receipt["through_wave"] == wave,
            "receipts-must-start-at-one-and-be-consecutive")
    body = {key: value for key, value in receipt.items() if key != "id"}
    require(checksum(body) == receipt["id"], "receipt-checksum-mismatch")
    expected = boundary_receipt(record, wave, expected_inventory(record, wave))
    require(receipt == expected, "receipt-inventory-mismatch")
    return expected


def receipt_count(record, count):
    last = record["manifest"]["sites"][-1]["wave"]
    require(1 <= count <= last, "receipt-count-outside-plan")


def bundle(record, paths):
    receipt_count(record, len(paths))
    receipts = []
    for wave, path in enumerate(paths, 1):
        source = read_json(path, MAX_EVIDENCE)
        receipts.append(checked_receipt(record, unpack_receipt(record, source, wave), wave))
    data = {"format": FORMAT, "plan_id": record["id"], "receipts": receipts}
    return {**data, "id": checksum(data)}


def load_bundle(record, path):
    data = read_json(path, MAX_EVIDENCE)
    keys(data, ("format", "plan_id", "receipts", "id"))
    require(data["format"] == FORMAT, "unsupported-handoff")
    require(data["plan_id"] == record["id"], "handoff-plan-mismatch")
    require(isinstance(data["receipts"], list), "invalid-receipt-sequence")
    receipt_count(record, len(data["receipts"]))
    require(checksum({k: v for k, v in data.items() if k != "id"}) == data["id"], "handoff-checksum-mismatch")
    for wave, receipt in enumerate(data["receipts"], 1):
        checked_receipt(record, receipt, wave)
    return data


def inspect(record, handoff, expected_id, required_wave):
    wave = len(handoff["receipts"])
    report = {"handoff_id": handoff["id"], "plan_id": record["id"], "through_wave": wave,
              "receipt_count": wave, "plan_consistent": True, "observation": "not-rechecked"}
    if expected_id is not None:
        require(HEX.fullmatch(expected_id), "invalid-expected-id")
    if required_wave is not None:
        wave_sites(record, required_wave)
    if expected_id is not None and expected_id != handoff["id"]:
        return {**report, "decision": "hold", "reason": "expected-handoff-id-mismatch"}
    if required_wave is not None and wave < required_wave:
        return {**report, "decision": "hold", "reason": "required-wave-missing"}
    return {**report, "decision": "consistent", "id_pinned": expected_id is not None}


def verify(record, report, roots):
    observed, _ = observations(record, roots)
    checked = attest_wave(record, observed, report["through_wave"])
    matches = checked["attestation"] == "passed"
    return {**report, "decision": "verified" if matches else "hold",
            "observation": "supplied-copies-match" if matches else "supplied-copies-differ", "recheck": checked}


def compare_handoffs(record, left, right):
    first, last = len(left["receipts"]), len(right["receipts"])
    old, new = expected_inventory(record, first), expected_inventory(record, last)
    old_phases = boundary_phases(record, first, "after")
    new_phases = boundary_phases(record, last, "after")
    checkpoints = []
    for label in sorted(old):
        if old_phases[label] == new_phases[label]:
            continue
        files = []
        for name in sorted(old[label]):
            before, after = old[label][name], new[label][name]
            files.extend({"patch": name, "file": key, "left": before.get(key), "right": after.get(key)}
                         for key in changes(before, after))
        checkpoints.append({"label": label, "left": old_phases[label], "right": new_phases[label],
                            "changed_files": files})
    relation = "same" if first == last else "advanced" if first < last else "earlier"
    return {"plan_id": record["id"], "relation": relation, "left_id": left["id"], "right_id": right["id"],
            "left_wave": first, "right_wave": last, "observation": "not-rechecked",
            "checkpoint_changes": checkpoints}
