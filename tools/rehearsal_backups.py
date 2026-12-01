"""Verify that missing recovery slots at a wave boundary can be rebuilt on private copies."""
from pathlib import Path
from tempfile import TemporaryDirectory

from rehearsal_inputs import (Invalid, bindings, changed_targets, changes, image, paths, require,
                              scratch_directory, snapshot)
from rehearsal_wave import boundary_phases


def archive_bindings(specs, roots):
    labels = {spec.partition("=")[0] for spec in specs}
    require(labels <= roots.keys(), "unknown-archive-label")
    archives = bindings(specs, [{"label": label} for label in labels])
    current = [root.resolve() for root in roots.values()]
    for archive in archives.values():
        location = archive.resolve()
        require(all(not root.is_relative_to(location) and not location.is_relative_to(root)
                    for root in current), "archive-overlaps-current-checkout")
    return archives


def rehearse_target(name, expected, current, actual, archive, directory):
    gaps = changes(expected, actual)
    findings = [{"file": key, "reason": "unexpected-or-changed-file",
                 "expected": expected.get(key), "observed": actual[key]}
                for key in gaps if key in actual]
    if findings or not gaps:
        return [], findings, None
    if archive is None:
        return [], [{"file": key, "reason": "archive-not-supplied"} for key in gaps], None

    try:
        donor = snapshot(archive, name)
    except Invalid as err:
        return [], [{"source": "archive", "reason": str(err)}], None
    hashes = image(donor)
    recovered = []
    for key in gaps:
        # Prefer the same slot when several named files have identical bytes.
        match = key if hashes.get(key) == expected[key] else next(
            (role for role, value in hashes.items() if value == expected[key]), None)
        if match is None:
            findings.append({"file": key, "expected": expected[key], "reason": "archive-bytes-missing"})
        else:
            current[key] = donor[match]
            recovered.append({"file": key, "archive_file": match, "sha256": expected[key], "bytes": len(donor[match])})
    if findings:
        return [], findings, hashes

    with TemporaryDirectory(dir=directory) as stage:
        files = paths(Path(stage), name)
        files["target"].parent.mkdir(parents=True)
        for key, data in current.items():
            files[key].write_bytes(data)
        require(image(snapshot(Path(stage), name)) == expected, "scratch-restore-verification-failed")
    return recovered, [], hashes


def rehearse(record, wave, roots, specs):
    phases = boundary_phases(record, wave, "after")
    archives = archive_bindings(specs, roots)
    captured, donors = {}, {}
    files, issues = [], []
    with scratch_directory([*roots.values(), *archives.values()]) as directory:
        for label, phase in phases.items():
            for name, row in record["targets"][label].items():
                key = label, name
                scope = {"label": label, "patch": name}
                try:
                    data = snapshot(roots[label], name)
                except Invalid as err:
                    issues.append({**scope, "source": "current", "reason": str(err)})
                    continue
                captured[key] = image(data)
                restored, findings, archive_image = rehearse_target(
                    name, row[phase], data, captured[key], archives.get(label), directory)
                if archive_image:
                    donors[key] = archive_image
                files.extend({**scope, **r} for r in restored)
                issues.extend({**scope, **r} for r in findings)
    for origin, locations, sampled in (("current", roots, captured), ("archive", archives, donors)):
        for label, name in changed_targets(locations, sampled):
            issues.append({"label": label, "patch": name, "source": origin, "reason": "input-changed"})
    state = "hold" if issues else "covered" if files else "intact"
    return {"state": state, "through_wave": wave, "checkpoints": phases,
            "targets_read": len(captured), "files": [] if issues else files, "issues": issues}
