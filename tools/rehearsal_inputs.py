"""Bounded, read-only checkout snapshots and the offline rollout manifest."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from fleet_preflight import PROFILES
from inspect_gateway import TARGETS

TARGET = {name: (relative, script) for name, relative, script in TARGETS}
BACKUP = {"debounce": ".bak-pre-debouncefifo", "router": ".bak-pre-overflowrouter"}
SLOTS = {
    family + str(i): suffix + ("" if i == 1 else "." + str(i))
    for family, suffix in (("install", ""), ("upgrade", ".upgrade"), ("reverse", ".reverse"))
    for i in range(1, 9)
}
LABEL = re.compile(r"[a-zA-Z0-9_-]{1,48}")
HEX = re.compile(r"[0-9a-f]{64}")
MAX_FILE = 2 * 1024 * 1024
MAX_TARGET = 16 * 1024 * 1024


class Invalid(ValueError):
    """Operator-facing, path-free validation error."""


def require(condition, detail):
    if not condition:
        raise Invalid(detail)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_regular(path, limit):
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode), "non-regular-input")
    require(before.st_size <= limit, "input-too-large")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        # Windows can report different ctime values for an open handle and a
        # pathname. Bind them using the same portable fields as the installers;
        # check ctime only between successive observations from the same API.
        require(os.path.samestat(before, opened) and before.st_mode == opened.st_mode
                and before.st_size == opened.st_size and before.st_mtime_ns == opened.st_mtime_ns,
                "input-changed")
        data = stream.read(limit + 1)
        require(len(data) <= limit, "input-too-large")
        require(fingerprint(os.fstat(stream.fileno())) == fingerprint(opened), "input-changed")
    require(fingerprint(path.lstat()) == fingerprint(before), "input-changed")
    return data


def keys(value, names):
    require(isinstance(value, dict) and set(value) == set(names), "unexpected-fields")


def read_json(path, limit=MAX_FILE):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "duplicate-json-key")
        return result
    try:
        return json.loads(read_regular(path, limit).decode("utf-8"), object_pairs_hook=unique)
    except Invalid:
        raise
    except (ValueError, RecursionError, OSError) as err:
        raise Invalid("unreadable-json") from err


def rollout(data):
    keys(data, ("format", "sites"))
    require(data["format"] == "hermes.rollout/v2", "unsupported-manifest")
    sites = data["sites"]
    require(isinstance(sites, list) and 1 <= len(sites) <= 24, "expected-1-to-24-sites")
    labels, waves = set(), set()
    for site in sites:
        keys(site, ("label", "profile", "wave", "require_pinned"))
        label, profile, wave = site["label"], site["profile"], site["wave"]
        require(isinstance(label, str) and LABEL.fullmatch(label) and label not in labels, "invalid-site-label")
        require(isinstance(profile, str) and profile in PROFILES, "unknown-profile")
        require(type(wave) is int and 1 <= wave <= 24, "invalid-wave")
        require(type(site["require_pinned"]) is bool, "invalid-source-policy")
        labels.add(label)
        waves.add(wave)
    require(waves == set(range(1, max(waves) + 1)), "waves-must-start-at-one-and-be-contiguous")
    return sorted(sites, key=lambda s: (s["wave"], s["label"]))


def bindings(specs, sites):
    result, locations = {}, set()
    for spec in specs:
        label, eq, value = spec.partition("=")
        require(eq and value and LABEL.fullmatch(label) and label not in result, "invalid-checkout-binding")
        root = Path(value).absolute()
        require(not root.is_symlink(), "linked-checkout-root")
        location = root.resolve()
        require(location not in locations, "repeated-checkout-root")
        locations.add(location)
        result[label] = root
    require(set(result) == {s["label"] for s in sites}, "checkout-labels-must-match-manifest")
    return result


def scratch_directory(roots):
    # gettempdir probes candidates by creating a file. Choose the directory
    # explicitly so even that probe cannot write into an operator input.
    configured = next((os.environ[k] for k in ("TMPDIR", "TEMP", "TMP") if os.environ.get(k)), None)
    default = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Temp" if os.name == "nt" else Path("/tmp")
    temp = Path(configured or default).resolve()
    require(all(not temp.is_relative_to(root.resolve()) for root in roots), "temp-directory-inside-input")
    return tempfile.TemporaryDirectory(prefix="hermes-rehearsal-", dir=temp)


def paths(root, name):
    target = root / TARGET[name][0]
    return {"target": target, **{key: target.with_name(target.name + BACKUP[name] + suffix)
                                  for key, suffix in SLOTS.items()}}


def snapshot(root, name):
    """Copy only named input bytes. Detect a renamed parent, added slot or mid-read change."""
    files = paths(root, name)
    parent = files["target"].parent
    directories = [root, root / "gateway"]
    if parent != directories[-1]:
        directories.append(parent)

    def directory_ids():
        identities = []
        for directory in directories:
            info = directory.lstat()
            require(stat.S_ISDIR(info.st_mode), "non-directory-or-linked-ancestor")
            identities.append((info.st_dev, info.st_ino))
        return identities

    def stamps():
        values = {}
        for key, path in files.items():
            try:
                values[key] = fingerprint(path.lstat())
            except FileNotFoundError:
                if key == "target":
                    raise Invalid("missing-target")
        return values

    try:
        parents = directory_ids()
        before = stamps()
        data = {}
        total = 0
        for key in before:
            data[key] = read_regular(files[key], min(MAX_FILE, MAX_TARGET - total))
            total += len(data[key])
        require(before == stamps() and parents == directory_ids(), "input-changed")
        return data
    except OSError as err:
        raise Invalid("unavailable-input") from err


def image(data):
    return {key: digest(value) for key, value in data.items()}


def changed_targets(roots, captured):
    """Re-read the whole set after the first sweep, retaining at most one target's bytes.

    Existing snapshots check for changes within a single read. A second sweep
    checks for later changes to targets read early in the fleet. Equal sampled
    content does not establish that the publisher was inactive between reads.
    """
    for (label, name), expected in captured.items():
        try:
            if image(snapshot(roots[label], name)) == expected:
                continue
        except Invalid:
            # The target was readable in the first sweep only.
            pass
        yield label, name


def valid_image(value):
    require(isinstance(value, dict) and "target" in value and set(value) <= {"target", *SLOTS}, "invalid-image")
    require(all(isinstance(v, str) and HEX.fullmatch(v) for v in value.values()), "invalid-digest")


def changes(expected, observed):
    return [k for k in sorted(set(expected) | set(observed)) if expected.get(k) != observed.get(k)]
