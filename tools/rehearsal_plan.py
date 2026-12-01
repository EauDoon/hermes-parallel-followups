"""Rehearse the two first-party installers only inside a fresh private directory."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from fleet_preflight import PROFILES
from inspect_gateway import PATCHES
from rehearsal_inputs import (HEX, SLOTS, TARGET, Invalid, changed_targets, digest, image, keys, paths,
                              read_json, require, rollout, snapshot, valid_image)

FORMAT = "hermes.rehearsal/v2"
KNOWN = ("UNPATCHED", "CURRENT", "PREVIOUS")
CAPTURE_ERRORS = {"input-changed", "input-too-large", "missing-target", "non-regular-input",
                  "non-directory-or-linked-ancestor", "unavailable-input"}
FAILURES = CAPTURE_ERRORS | {"inspection-failed", "unsupported-layout", "source-not-pinned",
                            "temporary-stage-failed", "installer-timed-out", "installer-failed",
                            "recovery-capacity-exhausted", "postcondition-failed", "rollback-unproven"}


def checksum(obj):
    return digest(json.dumps(obj, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii"))


def invoke(script, target, args):
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PATCHES / script),
                                 str(target), *args], capture_output=True, encoding="utf-8",
                                errors="replace", timeout=15, cwd=PATCHES)
    except subprocess.TimeoutExpired as err:
        raise Invalid("installer-timed-out") from err
    if result.returncode:
        if "no free" in result.stdout and "slot" in result.stdout:
            raise Invalid("recovery-capacity-exhausted")
        raise Invalid("installer-failed")
    return result.stdout.splitlines()


def status(script, target):
    lines = invoke(script, target, ["--status"])
    require(lines and lines[0].startswith("STATUS "), "inspection-failed")
    state = lines[0].removeprefix("STATUS ")
    require(state in KNOWN, "unsupported-layout")
    source = next((line for line in lines if line.startswith("source: ")), "")
    return state, source.startswith("source: matches pinned revision ")


def operation(initial, desired):
    if initial == desired:
        return "keep"
    if desired == "UNPATCHED":
        return "reverse"
    return "upgrade" if initial == "PREVIOUS" else "install"


def recovery_family(action, before):
    # Both installers use the ordinary backup when upgrading an installation
    # whose original backup is missing. Subsequent upgrades use .upgrade slots.
    return "install" if action == "upgrade" and "install1" not in before else action


def target_plan(root, stage, name, site):
    row = dict(before=None, after=None, initial=None, action=None, rollback_slot=None, error=None)
    try:
        data = snapshot(root, name)
        row["before"] = image(data)
        files = paths(stage, name)
        target = files["target"]
        target.parent.mkdir(parents=True, exist_ok=True)
        for key, value in data.items():
            files[key].write_bytes(value)
        script = TARGET[name][1]
        initial, pinned = status(script, target)
        row["initial"] = initial
        require(not site["require_pinned"] or pinned, "source-not-pinned")
        desired = PROFILES[site["profile"]][name]
        action = operation(initial, desired)
        row["action"] = action
        if action == "keep":
            row["after"] = row["before"]
            return row
        output = invoke(script, target, ["--reverse"] if action == "reverse" else [])
        expected_token = "REVERSED_OK" if action == "reverse" else "PATCHED_OK"
        require(output and output[0].split()[:1] == [expected_token], "postcondition-failed")
        require(status(script, target)[0] == desired, "postcondition-failed")
        after = snapshot(stage, name)
        require(after["target"] != data["target"] and
                all(after.get(k) == v for k, v in data.items() if k != "target"), "postcondition-failed")
        # Prefer a newly occupied slot over any previous identical copy.
        family = recovery_family(action, data)
        candidates = [k for k in SLOTS if k.startswith(family) and after.get(k) == data["target"]]
        require(candidates, "rollback-unproven")
        slot = min(candidates, key=lambda k: k in data)
        # Restore from disk, without substituting the original input bytes.
        target.write_bytes(files[slot].read_bytes())
        require(target.read_bytes() == data["target"] and status(script, target)[0] == initial,
                "rollback-unproven")
        row.update(after=image(after), rollback_slot=slot)
    except Invalid as err:
        row["error"] = str(err)
    except OSError:
        row["error"] = "temporary-stage-failed"
    return row


def installer_digests():
    return {name: digest((PATCHES / script).read_bytes()) for name, (_, script) in TARGET.items()}


def plan(sites, roots):
    # gettempdir probes candidates by creating a file. Choose the directory
    # explicitly so even that probe cannot write into an operator input.
    configured = next((os.environ[k] for k in ("TMPDIR", "TEMP", "TMP") if os.environ.get(k)), None)
    default = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Temp" if os.name == "nt" else Path("/tmp")
    temp = Path(configured or default).resolve()
    require(all(not temp.is_relative_to(root.resolve()) for root in roots.values()), "temp-directory-inside-input")
    targets = {}
    with tempfile.TemporaryDirectory(prefix="hermes-rehearsal-", dir=temp) as directory:
        for index, site in enumerate(sites):
            stage = Path(directory) / str(index)
            targets[site["label"]] = {name: target_plan(roots[site["label"]], stage, name, site) for name in TARGET}
    captured = {(label, name): row["before"] for label, rows in targets.items()
                for name, row in rows.items() if row["before"] is not None}
    for label, name in changed_targets(roots, captured):
        # A rehearsal based on an unstable source has no reusable before or after image.
        targets[label][name] = dict(before=None, after=None, initial=None, action=None,
                                    rollback_slot=None, error="input-changed")
    body = {"format": FORMAT, "manifest": {"format": "hermes.rollout/v2", "sites": sites},
            "installers": installer_digests(),
            "targets": targets}
    return {**body, "id": checksum(body)}


def load_plan(path):
    value = read_json(path)
    keys(value, ("format", "id", "manifest", "targets", "installers"))
    require(value["format"] == FORMAT, "unsupported-plan")
    require(checksum({k: v for k, v in value.items() if k != "id"}) == value["id"], "plan-checksum-mismatch")
    sites = rollout(value["manifest"])
    require(sites == value["manifest"]["sites"], "invalid-plan-order")
    keys(value["installers"], TARGET)
    require(all(isinstance(h, str) and HEX.fullmatch(h) for h in value["installers"].values()), "invalid-installers")
    keys(value["targets"], [s["label"] for s in sites])
    for site in sites:
        rows = value["targets"][site["label"]]
        keys(rows, TARGET)
        for name, row in rows.items():
            keys(row, ("before", "after", "initial", "action", "rollback_slot", "error"))
            before, after, initial = row["before"], row["after"], row["initial"]
            if before is not None:
                valid_image(before)
            require(initial is None or initial in KNOWN, "invalid-source-state")
            error = row["error"]
            if error is not None:
                require(isinstance(error, str) and error in FAILURES and after is None and
                        row["rollback_slot"] is None, "invalid-blocker")
                require(row["action"] is None or row["action"] in ("install", "upgrade", "reverse"), "invalid-action")
                continue
            valid_image(before)
            valid_image(after)
            require(initial in KNOWN, "invalid-source-state")
            action = operation(initial, PROFILES[site["profile"]][name])
            require(row["action"] == action, "invalid-action")
            if action == "keep":
                require(before == after and row["rollback_slot"] is None, "invalid-noop")
            else:
                slot = row["rollback_slot"]
                require(isinstance(slot, str) and slot in SLOTS and slot.startswith(recovery_family(action, before))
                        and after.get(slot) == before["target"] and before["target"] != after["target"]
                        and all(after.get(k) == v for k, v in before.items() if k != "target")
                        and set(after) - set(before) <= {slot}, "invalid-rollback-proof")
    return value


def steps(plan):
    result = []
    for site in plan["manifest"]["sites"]:
        order = ("debounce", "router") if site["profile"] == "parallel" else ("router", "debounce")
        for name in order:
            row = plan["targets"][site["label"]][name]
            if not row["error"] and row["action"] != "keep":
                result.append((site["label"], name))
    return result


def summary(plan):
    sites = plan["manifest"]["sites"]
    wave_states = []
    may_advance = True
    for wave in sorted({site["wave"] for site in sites}):
        labels = [s["label"] for s in sites if s["wave"] == wave]
        failures = [{"label": label, "patch": name, "reason": row["error"]}
                    for label in labels for name, row in plan["targets"][label].items() if row["error"]]
        gate = "held" if not may_advance else "blocked" if failures else "ready"
        wave_states.append({"wave": wave, "sites": labels, "gate": gate, "failures": failures})
        may_advance = may_advance and not failures
    capacity = []
    for label, name in steps(plan):
        row = plan["targets"][label][name]
        family = recovery_family(row["action"], row["before"])
        used = sum(k.startswith(family) for k in row["after"])
        capacity.append({"label": label, "patch": name, "action": row["action"], "slot": row["rollback_slot"],
                         "family": family, "new_slot": row["rollback_slot"] not in row["before"], "remaining_in_family": 8 - used})
    return {"ready": may_advance, "waves": wave_states, "capacity": capacity, "transitions": len(capacity)}
