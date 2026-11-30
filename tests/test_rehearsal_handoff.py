"""Portable wave evidence, archive comparisons, and fresh offline verification."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_installer_status import DEBOUNCE, ROUTER, unpatched
from test_rehearsal import BASE, RUN, call, decoded, inventory, site


def save(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def rehash(obj):
    body = {k: v for k, v in obj.items() if k != "id"}
    obj["id"] = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
    return obj


class HandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage = tempfile.TemporaryDirectory()
        cls.addClassCleanup(storage.cleanup)
        cls.directory = Path(storage.name)
        cls.labels = ("alpha", "idle", "bravo")
        cls.before = cls.directory / "before"
        for label in cls.labels:
            root = cls.before / label
            (root / BASE).parent.mkdir(parents=True)
            (root / BASE).write_text(unpatched(DEBOUNCE), encoding="utf-8")
            (root / RUN).write_text(unpatched(ROUTER), encoding="utf-8")
        manifest = save(cls.directory / "manifest.json", {"format": "hermes.rollout/v2", "sites": [
            site("alpha", "fifo"), site("idle", "base", 2), site("bravo", "fifo", 3)]})
        cls.plan = save(cls.directory / "plan.json", decoded(call("plan", "--manifest", manifest, *cls.bind(cls.before))))
        volumes = [{"id": "volume", "sites": cls.labels, "available_bytes": 100000, "reserve_bytes": 0,
                    "min_free_slots": 0}]
        cls.budget = save(cls.directory / "budget.json", {"format": "hermes.recovery-budget/v1", "volumes": volumes})
        cls.first = cls.directory / "first"
        shutil.copytree(cls.before, cls.first)
        cls.apply(cls.first / "alpha" / BASE)
        cls.last = cls.directory / "last"
        shutil.copytree(cls.first, cls.last)
        cls.apply(cls.last / "bravo" / BASE)
        cls.attestations = []
        for wave, root in enumerate((cls.first, cls.first, cls.last), 1):
            result = decoded(call("attest", cls.plan, "--through-wave", wave, *cls.bind(root)))
            cls.attestations.append(save(cls.directory / ("wave-%s.json" % wave), result))
        cls.completed_wave = save(cls.directory / "completed.json", decoded(call(
            "wave", cls.plan, "--wave", 1, "--budget", cls.budget, *cls.bind(cls.first))))

    @classmethod
    def bind(cls, root):
        return [label + "=" + str(root / label) for label in cls.labels]

    @staticmethod
    def apply(target):
        result = subprocess.run([sys.executable, "-I", "-B", str(DEBOUNCE), str(target)], capture_output=True)
        if result.returncode:
            raise AssertionError(result.stdout)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)

    def bundle(self, n):
        value = decoded(call("handoff", self.plan, *self.attestations[:n]))
        return save(self.tmp / ("bundle-%s.json" % n), value), value

    def test_archive_accepts_genuine_envelopes_and_validates_portable_history(self):
        path, packed = self.bundle(3)
        receipt = json.loads(self.attestations[0].read_bytes())["receipt"]
        raw = save(self.tmp / "raw.json", receipt)
        historical_wave = json.loads(self.completed_wave.read_bytes())
        historical_wave.pop("reserve_met")  # genuine 2.1 envelope did not carry this field
        historical_wave = save(self.tmp / "wave-2.1.json", historical_wave)
        for form in (raw, historical_wave, self.completed_wave):
            result = decoded(call("handoff", self.plan, form, *self.attestations[1:]))
            self.assertEqual(result, packed)
        inspected = decoded(call("inspect-handoff", self.plan, path, "--expect-id", packed["id"], "--require-through", 3))
        self.assertEqual((inspected["decision"], inspected["observation"], inspected["id_pinned"]),
                         ("consistent", "not-rechecked", True))
        self.assertNotIn(str(self.directory), json.dumps(packed))
        self.assertEqual(set(packed), {"format", "id", "plan_id", "receipts"})
        self.assertEqual(packed["receipts"][0]["inventory_sha256"], packed["receipts"][1]["inventory_sha256"])
        self.assertNotEqual(packed["receipts"][0]["id"], packed["receipts"][1]["id"])

    def test_compare_noop_real_progress_and_rewind(self):
        one, _ = self.bundle(1)
        two, _ = self.bundle(2)
        three, _ = self.bundle(3)
        same = decoded(call("compare-handoffs", self.plan, two, two))
        self.assertEqual((same["relation"], same["checkpoint_changes"]), ("same", []))
        none = decoded(call("compare-handoffs", self.plan, one, two))
        self.assertEqual(none["relation"], "advanced")
        self.assertEqual(none["checkpoint_changes"], [{"label": "idle", "left": "before", "right": "after", "changed_files": []}])
        rewound = decoded(call("compare-handoffs", self.plan, three, one))
        self.assertEqual(rewound["relation"], "earlier")
        changes = next(s for s in rewound["checkpoint_changes"] if s["label"] == "bravo")["changed_files"]
        self.assertEqual({(c["patch"], c["file"]) for c in changes}, {("debounce", "target"), ("debounce", "install1")})

    def test_reverify_locates_backup_drift_and_applies_trusted_floor(self):
        one, packed = self.bundle(1)
        moved = self.tmp / "relocated"
        shutil.copytree(self.first, moved)
        original = inventory(moved)
        result = decoded(call("verify-handoff", self.plan, one, "--expect-id", packed["id"], *self.bind(moved)))
        self.assertEqual(result["decision"], "verified")
        self.assertEqual(result["recheck"]["receipt"], packed["receipts"][-1])
        self.assertEqual(inventory(moved), original)
        (moved / "alpha" / BASE).with_name("base.py.bak-pre-debouncefifo").write_bytes(b"changed copy")
        drift = decoded(call("verify-handoff", self.plan, one, *self.bind(moved)), 1)
        self.assertEqual(drift["observation"], "supplied-copies-differ")
        self.assertEqual([(r["label"], r["file"]) for r in drift["recheck"]["differences"]], [("alpha", "install1")])
        self.assertNotIn("receipt", drift["recheck"])
        for flag, value, reason in (("--expect-id", "0" * 64, "expected-handoff-id-mismatch"),
                                    ("--require-through", 2, "required-wave-missing")):
            report = decoded(call("verify-handoff", self.plan, one, flag, value, *self.bind(moved)), 1)
            self.assertEqual((report["reason"], report["observation"]), (reason, "not-rechecked"))

    def test_recomputed_checksums_and_invalid_envelopes_fail(self):
        one, packed = self.bundle(1)
        bad = packed["receipts"][0]
        bad["inventory_sha256"] = "1" * 64
        rehash(bad)
        save(one, rehash(packed))
        error = call("inspect-handoff", self.plan, one)
        self.assertEqual(error.returncode, 2)
        self.assertIn("receipt-inventory-mismatch", error.stderr)
        receipt = json.loads(self.attestations[0].read_bytes())["receipt"]
        for field, value in (("plan_id", "0" * 64), ("through_wave", True), ("id", "f" * 64)):
            bad = save(self.tmp / "bad.json", {**receipt, field: value})
            self.assertEqual(call("handoff", self.plan, bad).returncode, 2)
        for files in ((self.attestations[1],), (self.attestations[0], self.attestations[0]),
                      (self.attestations[0], self.attestations[2])):
            self.assertEqual(call("handoff", self.plan, *files).returncode, 2)
        full = json.loads(self.completed_wave.read_bytes())
        full["attestation"]["differences"] = [{"target": "changed"}]
        self.assertEqual(call("handoff", self.plan, save(self.tmp / "inconsistent.json", full)).returncode, 2)
        oversized = self.tmp / "large"
        oversized.write_bytes(b" " * (128 * 1024 + 1))
        self.assertIn("input-too-large", call("inspect-handoff", self.plan, oversized).stderr)

    def test_low_reserve_does_not_erase_completed_wave_receipt(self):
        budget = json.loads(self.budget.read_bytes())
        budget["volumes"][0].update(available_bytes=0, reserve_bytes=1, min_free_slots=8)
        path = save(self.tmp / "budget.json", budget)
        complete = decoded(call("wave", self.plan, "--wave", 1, "--budget", path, *self.bind(self.first)))
        self.assertEqual((complete["state"], complete["eligible"], complete["reserve_met"]), ("complete", [], False))
        self.assertEqual(complete["attestation"]["receipt"], json.loads(self.attestations[0].read_bytes())["receipt"])
        self.assertEqual({r["reason"] for r in complete["volumes"][0]["failures"]}, {"slot-reserve", "byte-reserve"})
        saving = save(self.tmp / "historical.json", complete)
        self.assertEqual(decoded(call("handoff", self.plan, saving))["receipts"], [complete["attestation"]["receipt"]])
        hold = decoded(call("wave", self.plan, "--wave", 3, "--budget", path, *self.bind(self.first)), 1)
        self.assertEqual((hold["reason"], hold["eligible"]), ("insufficient-recovery-reserve", []))


if __name__ == "__main__":
    unittest.main()
