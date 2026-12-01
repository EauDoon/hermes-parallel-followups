"""Observe fixed files and reconstruct an offline rollout from its saved plan."""
from pathlib import Path

from rehearsal_inputs import Invalid, TARGET, changed_targets, changes, image, paths, snapshot
from rehearsal_plan import checksum, steps


def entries(record, sequence, rollback=False):
    rows = []
    for label, name in sequence:
        row = record["targets"][label][name]
        entry = {"label": label, "patch": name, "action": row["action"],
                 "target": TARGET[name][0], "expected_sha256": row["after"]["target"]}
        if rollback:
            slot = row["rollback_slot"]
            entry.update(action="restore-saved-bytes", recovery_file=paths(Path(), name)[slot].as_posix(),
                         expected_sha256=row["before"]["target"], keep_recovery_copies=True)
        rows.append(entry)
    return rows


def fleet_hash(record, images):
    inventory = {label: {name: images[label, name] for name in rows}
                 for label, rows in record["targets"].items()}
    return checksum(inventory)


def inventory_observations(record, roots):
    observed, sizes = {}, {}
    for label, rows in record["targets"].items():
        for name in rows:
            try:
                data = snapshot(roots[label], name)
                observed[label, name] = image(data)
                sizes[label, name] = {role: len(contents) for role, contents in data.items()}
            except Invalid as err:
                observed[label, name] = str(err)
    captured = {key: observed[key] for key in sizes}
    for key in changed_targets(roots, captured):
        observed[key] = "input-changed"
        del sizes[key]
    return observed, sizes



def observations(record, roots):
    observed, sizes = inventory_observations(record, roots)
    return observed, {key: lengths["target"] for key, lengths in sizes.items()}


def compare_images(record, observed, phases):
    differences = []
    for (label, name), actual in sorted(observed.items()):
        phase = phases[label]
        if phase is None:
            continue
        expected = record["targets"][label][name][phase]
        if isinstance(actual, str) or expected is None:
            differences.append({"label": label, "patch": name, "checkpoint": phase,
                                "reason": actual if isinstance(actual, str) else "no-rehearsed-image"})
            continue
        for key in changes(expected, actual):
            differences.append({"label": label, "patch": name, "checkpoint": phase, "file": key, "expected": expected.get(key),
                                "observed": actual.get(key)})
    return differences


def recover(record, observed, rollback_started=False):
    order = steps(record)
    labels = {}
    invalid = []
    for key, actual in observed.items():
        label, name = key
        row = record["targets"][label][name]
        before, after = row["before"], row["after"]
        if actual == before:
            labels[key] = "initial"
        elif actual == after:
            labels[key] = "applied"
        elif actual == {**after, "target": before["target"]}:
            labels[key] = "restored"
        else:
            invalid.append({"label": label, "patch": name, "reason": actual if isinstance(actual, str)
                            else "unrecognized-image", "before_changes": changes(before, actual)
                            if isinstance(actual, dict) else [], "after_changes": changes(after, actual)
                            if isinstance(actual, dict) else []})
    if invalid:
        return {"state": "hold", "reason": "unknown-target-or-backup", "targets": invalid}
    # A valid interrupted rollout has an applied prefix, optionally followed
    # by restored targets and untouched targets. Reused backups can make a
    # restored target byte-identical to an untouched one.
    done = 0
    while done < len(order) and labels[order[done]] == "applied":
        done += 1
    if any(labels[key] == "applied" for key in order[done:]):
        return {"state": "hold", "reason": "non-prefix-rollout"}
    has_restored = any(labels[key] == "restored" for key in order)
    if has_restored:
        last = max(i for i, key in enumerate(order) if labels[key] == "restored")
        for key in order[done:last]:
            label, name = key
            row = record["targets"][label][name]
            if labels[key] == "initial" and row["rollback_slot"] not in row["before"]:
                return {"state": "hold", "reason": "non-prefix-rollback"}
        if last == done and not rollback_started:
            # The installer writes its recovery file before atomically replacing
            # the target. That interruption leaves exactly the first restore image.
            label, name = order[done]
            return {"state": "hold", "reason": "backup-written-or-target-restored",
                    "completed": done, "label": label, "patch": name,
                    "possible_histories": ["stopped-before-target-replacement", "operator-rollback"]}
    if has_restored or rollback_started:
        return {"state": "rolling-back" if done else "rolled-back", "completed": done,
                "rollback": entries(record, reversed(order[:done]), rollback=True), "replan_before_forward": True}
    state = "complete" if done == len(order) else "partial" if done else "initial"
    return {"state": state, "completed": done, "resume": entries(record, order[done:]),
            "rollback": entries(record, reversed(order[:done]), rollback=True)}
