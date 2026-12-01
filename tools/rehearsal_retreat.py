"""Rehearse only the reverse steps needed to preserve a selected rollout wave."""
from pathlib import Path
import shutil

from rehearsal_inputs import Invalid, changed_targets, image, paths, require, scratch_directory, snapshot
from rehearsal_observe import compare_images, observations, recover
from rehearsal_plan import checksum, steps


def restored_image(data, name, slot, expected, roots):
    """Copy a complete patch inventory, then restore from its actual staged backup."""
    with scratch_directory(roots.values()) as directory:
        root = Path(directory)
        files = paths(root, name)
        files["target"].parent.mkdir(parents=True)
        for role, contents in data.items():
            files[role].write_bytes(contents)
        shutil.copyfile(files[slot], files["target"])
        result = image(snapshot(root, name))
        require(result == expected, "scratch-retreat-verification-failed")
        return result


def rehearse(record, keep, roots, rollback_started):
    sites = record["manifest"]["sites"]
    require(0 <= keep <= sites[-1]["wave"], "wave-outside-plan")
    phases = {s["label"]: "after" if s["wave"] <= keep else "before" for s in sites}
    order = steps(record)
    cutoff = sum(phases[label] == "after" for label, _ in order)
    base = {"keep_through": keep, "rollback_started": rollback_started, "checkpoint_transitions": cutoff}
    observed, _ = observations(record, roots)
    progress = recover(record, observed, rollback_started)
    if progress["state"] == "hold":
        return {**base, **progress, "restores": []}
    applied = progress["completed"]
    base["applied_transitions"] = applied
    if applied < cutoff:
        return {**base, "state": "hold", "reason": "boundary-ahead-of-applied-prefix", "restores": []}

    projected = dict(observed)
    restores = []
    for label, name in reversed(order[cutoff:applied]):
        key = label, name
        try:
            data = snapshot(roots[label], name)
            require(image(data) == observed[key], "input-changed")
        except Invalid:
            return {**base, "state": "hold", "reason": "input-changed", "label": label, "patch": name, "restores": []}
        row = record["targets"][label][name]
        slot = row["rollback_slot"]
        expected = {**observed[key], "target": row["before"]["target"]}
        projected[key] = restored_image(data, name, slot, expected, roots)
        restores.append({"label": label, "patch": name, "slot": slot, "bytes": len(data[slot]),
                         "from_sha256": observed[key]["target"], "restored_sha256": projected[key]["target"]})

    if restores:
        unstable = [{"label": label, "patch": name} for label, name in changed_targets(roots, observed)]
        if unstable:
            return {**base, "state": "hold", "reason": "input-changed", "targets": unstable, "restores": []}

    differences = compare_images(record, projected, phases)
    # Keeping rollback evidence may add named slots to an earlier checkpoint.
    # A changed source or any other mismatch would invalidate the rehearsal.
    require(all(d.get("file") != "target" and d["expected"] is None and d["observed"] is not None
                for d in differences), "scratch-retreat-boundary-mismatch")
    inventory = {label: {name: projected[label, name] for name in record["targets"][label]} for label in phases}
    return {**base, "state": "rehearsed" if restores else "already-at-source-boundary",
            "restores": restores, "projected_inventory_sha256": checksum(inventory),
            "strict_boundary_match": not differences, "boundary_differences": differences}
