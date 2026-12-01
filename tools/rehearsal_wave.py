"""Wave-boundary evidence and recovery-volume admission for offline observations."""
from rehearsal_inputs import LABEL, keys, require
from rehearsal_observe import compare_images, entries, recover
from rehearsal_plan import checksum, steps, summary


def wave_sites(record, wave):
    members = [s["label"] for s in record["manifest"]["sites"] if s["wave"] == wave]
    require(members, "wave-outside-plan")
    return members


def boundary_phases(record, wave, current_phase):
    wave_sites(record, wave)
    phases = {}
    for site in record["manifest"]["sites"]:
        phase = current_phase
        if site["wave"] < wave:
            phase = "after"
        if site["wave"] > wave:
            phase = "before"
        phases[site["label"]] = phase
    return phases


def boundary_receipt(record, wave, inventory):
    receipt = {"format": "hermes.wave-attestation/v1", "plan_id": record["id"],
               "through_wave": wave, "inventory_sha256": checksum(inventory)}
    return {**receipt, "id": checksum(receipt)}


def attest_wave(record, observed, wave):
    phases = boundary_phases(record, wave, "after")
    differences = compare_images(record, observed, phases)
    report = {"through_wave": wave, "targets_checked": len(observed), "checkpoints": phases,
              "attestation": "failed" if differences else "passed", "differences": differences}
    if not differences:
        inventory = {label: {name: observed[label, name] for name in record["targets"][label]}
                     for label in phases}
        report["receipt"] = boundary_receipt(record, wave, inventory)
    return report


def budget_for(data, sites):
    keys(data, ("format", "volumes"))
    require(data["format"] == "hermes.recovery-budget/v1", "unsupported-budget")
    volumes = data["volumes"]
    require(isinstance(volumes, list) and 1 <= len(volumes) <= len(sites), "invalid-volume-count")
    labels, ids = set(), set()
    for volume in volumes:
        keys(volume, ("id", "sites", "available_bytes", "reserve_bytes", "min_free_slots"))
        name = volume["id"]
        require(isinstance(name, str) and LABEL.fullmatch(name) and name not in ids, "invalid-volume-id")
        ids.add(name)
        members = volume["sites"]
        require(isinstance(members, list) and 1 <= len(members) <= len(sites), "invalid-volume-sites")
        for label in members:
            require(isinstance(label, str) and LABEL.fullmatch(label) and label not in labels,
                    "invalid-or-duplicate-volume-site")
            labels.add(label)
        for field in ("available_bytes", "reserve_bytes"):
            require(type(volume[field]) is int and 0 <= volume[field] <= 2**63 - 1, "invalid-byte-budget")
        slots = volume["min_free_slots"]
        require(type(slots) is int and 0 <= slots <= 8, "invalid-slot-reserve")
    require(labels == {s["label"] for s in sites}, "budget-sites-must-match-manifest")
    return sorted(volumes, key=lambda v: v["id"])


def capacity_report(record, members, remaining, sizes, volumes):
    """Budget new retained copies only. available_bytes is observed at this checkpoint."""
    rows = [r for r in summary(record)["capacity"] if r["label"] in members]
    remaining = set(remaining)
    reports = []
    for volume in volumes:
        sites = sorted(set(members).intersection(volume["sites"]))
        if not sites:
            continue
        targets, needed, failures = [], 0, []
        for row in rows:
            key = (row["label"], row["patch"])
            if key[0] not in sites:
                continue
            pending = key in remaining
            add = sizes[key] if pending and row["new_slot"] else 0
            needed += add
            targets.append({"label": key[0], "patch": key[1], "slot": row["slot"], "pending": pending,
                            "additional_backup_bytes": add, "free_slots_after": row["remaining_in_family"]})
            if row["remaining_in_family"] < volume["min_free_slots"]:
                failures.append({"reason": "slot-reserve", "label": key[0], "patch": key[1]})
        balance = volume["available_bytes"] - needed
        if balance < volume["reserve_bytes"]:
            failures.append({"reason": "byte-reserve", "shortfall_bytes": volume["reserve_bytes"] - balance})
        reports.append({"volume": volume["id"], "sites": sites, "available_bytes": volume["available_bytes"],
                        "reserve_bytes": volume["reserve_bytes"], "min_free_slots": volume["min_free_slots"],
                        "additional_backup_bytes": needed, "available_after_bytes": balance,
                        "targets": targets, "failures": failures})
    return reports


def admission(record, observed, sizes, wave, volumes):
    phases = boundary_phases(record, wave, None)
    members = [label for label, phase in phases.items() if phase is None]
    report = {"wave": wave, "members": members, "state": "hold", "eligible": []}
    # Prove prior waves still match their attested targets and future waves have
    # not started, using the current snapshots rather than a stored receipt.
    differences = compare_images(record, observed, phases)
    if differences:
        return {**report, "reason": "outside-wave-drift", "differences": differences}
    progress = recover(record, observed)
    if progress["state"] not in ("initial", "partial", "complete"):
        return {**report, "reason": progress.get("reason", "rollback-observed"),
                "recovery_state": progress["state"]}
    order = steps(record)
    remaining = [key for key in order[progress["completed"]:] if key[0] in members]
    volumes = capacity_report(record, members, remaining, sizes, volumes)
    report["volumes"] = volumes
    report["reserve_met"] = not any(v["failures"] for v in volumes)
    if not remaining:
        # A budget affects prospective writes. It cannot invalidate source bytes
        # already observed at an exact boundary. Keep its findings for review.
        return {**report, "state": "complete", "attestation": attest_wave(record, observed, wave)}
    if not report["reserve_met"]:
        return {**report, "reason": "insufficient-recovery-reserve", "withheld_transitions": len(remaining)}
    return {**report, "state": "admitted", "eligible": entries(record, remaining)}


def forecast(record, observed, sizes, volumes):
    """Carry retained recovery costs forward from a proven prefix, volume by volume."""
    progress = recover(record, observed)
    if progress["state"] not in ("initial", "partial", "complete"):
        report = {"state": "hold", "reason": progress.get("reason", "rollback-observed"),
                  "recovery_state": progress["state"]}
        for field in ("label", "patch", "targets"):
            if field in progress:
                report[field] = progress[field]
        return report

    remaining = steps(record)[progress["completed"]:]
    balances = {v["id"]: v["available_bytes"] for v in volumes}
    shortfalls = dict.fromkeys(balances, 0)
    waves = []
    first_failure = None
    for wave in summary(record)["waves"]:
        number, members = wave["wave"], wave["sites"]
        pending = [key for key in remaining if key[0] in members]
        prior_failure = first_failure
        reports = []
        state = "no-pending-transitions"
        if pending:
            budgets = [dict(v, available_bytes=balances[v["id"]]) for v in volumes]
            reports = capacity_report(record, members, pending, sizes, budgets)
            state = "fits"
            for volume in reports:
                name = volume["volume"]
                balances[name] = volume["available_after_bytes"]
                shortfalls[name] = max(shortfalls[name], volume["reserve_bytes"] - balances[name])
                if volume["failures"]:
                    state = "shortfall"
                    if first_failure is None:
                        first_failure = number
        waves.append({"wave": number, "pending_transitions": len(pending),
                      "state": "conditional" if prior_failure is not None else state,
                      "conditional_on_resolving_wave": prior_failure, "volumes": reports})

    totals = [{"volume": v["id"], "available_bytes": v["available_bytes"],
               "additional_backup_bytes": v["available_bytes"] - balances[v["id"]],
               "projected_available_bytes": balances[v["id"]],
               "minimum_extra_bytes": shortfalls[v["id"]]} for v in volumes]
    return {"state": "insufficient" if first_failure is not None else "fits",
            "completed_transitions": progress["completed"], "remaining_transitions": len(remaining),
            "first_failing_wave": first_failure, "waves": waves, "volumes": totals}
