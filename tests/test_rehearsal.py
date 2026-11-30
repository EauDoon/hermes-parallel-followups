"""Black-box acceptance for the offline fleet rehearsal workflow."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_installer_status import DEBOUNCE, FIXTURE, ROOT, ROUTER, router_install, unpatched


CLI = ROOT / "tools/rehearse.py"
BASE = Path("gateway/platforms/base.py")
RUN = Path("gateway/run.py")


def call(*args, env=None):
    return subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)], capture_output=True,
                          encoding="utf-8", check=False, timeout=30, env=env)


def decoded(result, expected=0):
    if result.returncode != expected:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout)


def site(label="alpha", profile="parallel", wave=1, pinned=False):
    return {"label": label, "profile": profile, "wave": wave, "require_pinned": pinned}


def inventory(root):
    return {p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


class RehearsalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.root = self.directory / "checkout"
        (self.root / BASE).parent.mkdir(parents=True)
        for target, script in ((BASE, DEBOUNCE), (RUN, ROUTER)):
            # Top-level code must never execute, even after an install in the sandbox.
            source = unpatched(script) + "\nraise RuntimeError('OPERATOR_SOURCE_EXECUTED')\n"
            (self.root / target).write_bytes(source.replace("\n", "\r\n").encode("utf-8"))
        self.binding = "alpha=" + str(self.root)
        self.manifest = self.directory / "manifest.json"

    def create(self, name="plan", sites=None, extras=(), expected=0):
        self.manifest.write_text(json.dumps({"format": "hermes.rollout/v2", "sites": sites or [site()]}),
                                 encoding="utf-8")
        result = call("plan", "--manifest", self.manifest, self.binding, *extras)
        record = decoded(result, expected)
        self.assertNotIn(str(self.directory), result.stdout)
        path = self.directory / (name + ".json")
        path.write_text(result.stdout, encoding="utf-8")
        return path, record

    def apply_fixture(self, script, relative, *args):
        result = subprocess.run([sys.executable, "-I", "-B", str(script), str(self.root / relative), *args],
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_profiles_waves_capacity_drill_and_scenario_comparison(self):
        before = inventory(self.root)
        beta = self.directory / "beta"
        shutil.copytree(self.root, beta)
        extra = ("beta=" + str(beta),)
        sites = [site("beta", "fifo", 2), site()]
        first, record = self.create(sites=sites, extras=extra)
        self.assertEqual([s["label"] for s in record["manifest"]["sites"]], ["alpha", "beta"])
        assessment = decoded(call("show", first))
        self.assertEqual([w["gate"] for w in assessment["waves"]], ["ready", "ready"])
        self.assertEqual(assessment["transitions"], 3)
        self.assertTrue(all(r["remaining_in_family"] == 7 for r in assessment["capacity"]))
        cut = decoded(call("drill", first, "--after", 2))
        self.assertEqual([r["patch"] for r in cut["rollback"]], ["router", "debounce"])
        self.assertEqual([r["label"] for r in cut["remaining"]], ["beta"])
        second, _ = self.create("alternative", sites=[site("alpha", "base"), site("beta", "fifo", 2)], extras=extra)
        delta = decoded(call("compare", first, second))
        self.assertEqual((delta["transition_delta"], delta["new_slot_delta"]), (-2, -2))
        self.assertEqual(inventory(self.root), before)
        self.assertEqual(self.create("repeat", sites=sites, extras=extra)[1]["id"], record["id"])

    def test_restart_attestation_backup_drift_and_rollback_progress(self):
        path, plan = self.create()
        self.assertEqual(decoded(call("recover", path, self.binding))["state"], "initial")
        self.assertEqual(decoded(call("attest", path, self.binding), 1)["attestation"], "failed")
        self.apply_fixture(DEBOUNCE, BASE)
        partial = decoded(call("recover", path, self.binding))
        self.assertEqual((partial["state"], partial["resume"][0]["patch"]), ("partial", "router"))
        self.apply_fixture(ROUTER, RUN)
        self.assertEqual(decoded(call("attest", path, self.binding))["attestation"], "passed")
        self.assertEqual(decoded(call("recover", path, self.binding))["state"], "complete")
        drift = decoded(call("drift", path, self.binding), 1)
        self.assertEqual({d["file"] for d in drift["differences"]}, {"target", "install1"})
        for entry in decoded(call("drill", path, "--after", 2))["rollback"]:
            backup = self.root / entry["recovery_file"]
            contents = backup.read_bytes()
            self.assertEqual(hashlib.sha256(contents).hexdigest(), entry["expected_sha256"])
            (self.root / entry["target"]).write_bytes(contents)
            state = decoded(call("recover", path, "--rollback-started", self.binding))["state"]
            self.assertEqual(state, "rolling-back" if entry["patch"] == "router" else "rolled-back")
        backup.write_bytes(b"changed at the same occupied slot")
        unknown = decoded(call("recover", path, self.binding), 1)
        self.assertEqual(unknown["reason"], "unknown-target-or-backup")
        self.assertNotIn("resume", unknown)
        self.assertEqual(plan["targets"]["alpha"]["debounce"]["rollback_slot"], "install1")

    def test_out_of_order_and_unknown_sources_hold(self):
        path, _ = self.create()
        self.apply_fixture(ROUTER, RUN)
        self.assertEqual(decoded(call("recover", path, self.binding), 1)["reason"], "non-prefix-rollout")
        with (self.root / RUN).open("ab") as stream:
            stream.write(b"# unrelated edit\n")
        self.assertEqual(decoded(call("recover", path, self.binding), 1)["reason"], "unknown-target-or-backup")

    def test_prior_generation_rollback_reverse_and_slot_reuse(self):
        old = router_install(FIXTURE.read_bytes().decode("utf-8")).encode("utf-8")
        (self.root / RUN).write_bytes(old)
        backup = (self.root / BASE).with_name("base.py.bak-pre-debouncefifo")
        backup.write_bytes((self.root / BASE).read_bytes())
        _, missing_original = self.create("missing-original")
        self.assertEqual(missing_original["targets"]["alpha"]["router"]["rollback_slot"], "install1")
        (self.root / RUN).with_name("run.py.bak-pre-overflowrouter").write_bytes(b"original install")
        path, plan = self.create()
        rows = plan["targets"]["alpha"]
        self.assertEqual((rows["router"]["action"], rows["router"]["rollback_slot"]), ("upgrade", "upgrade1"))
        self.assertEqual(rows["router"]["before"]["target"], rows["router"]["after"]["upgrade1"])
        capacity = decoded(call("show", path))["capacity"]
        self.assertEqual([r["new_slot"] for r in capacity], [False, True])
        reverse, _ = self.create("reverse", sites=[site(profile="base")])
        drill = decoded(call("drill", reverse, "--after", 1))
        self.assertEqual(drill["completed"][0]["action"], "reverse")
        self.assertEqual(drill["rollback"][0]["expected_sha256"], hashlib.sha256(old).hexdigest())

    def test_failed_canary_holds_later_wave_and_recovery_refuses(self):
        beta = self.directory / "beta"
        shutil.copytree(self.root, beta)
        for i in range(1, 9):
            suffix = "" if i == 1 else "." + str(i)
            (self.root / BASE).with_name("base.py.bak-pre-debouncefifo" + suffix).write_bytes(b"different")
        path, _ = self.create(sites=[site(), site("beta", "base", 2)], extras=["beta=" + str(beta)], expected=1)
        waves = decoded(call("show", path), 1)["waves"]
        self.assertEqual([w["gate"] for w in waves], ["blocked", "held"])
        self.assertEqual(waves[0]["failures"][0]["reason"], "recovery-capacity-exhausted")
        self.assertEqual(decoded(call("drill", path, "--after", 0), 1)["reason"], "blocked-rehearsal")
        pinned, _ = self.create("pin", sites=[site(pinned=True)], expected=1)
        self.assertEqual(decoded(call("show", pinned), 1)["waves"][0]["failures"][0]["reason"], "source-not-pinned")

    def test_untrusted_inputs_limits_and_snapshot_confinement(self):
        path, record = self.create()
        record["targets"]["alpha"]["debounce"]["after"]["target"] = "0" * 64
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertIn("plan-checksum-mismatch", call("recover", path, self.binding).stderr)
        self.manifest.write_text('{"format":1,"format":2,"sites":[]}', encoding="utf-8")
        self.assertIn("duplicate-json-key", call("plan", "--manifest", self.manifest, self.binding).stderr)
        (self.root / RUN).write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        _, oversized = self.create(expected=1)
        self.assertEqual(oversized["targets"]["alpha"]["router"]["error"], "input-too-large")
        env = {**os.environ, "TMPDIR": str(self.root)}
        mtime = self.root.stat().st_mtime_ns
        self.assertIn("temp-directory-inside-input", call("plan", "--manifest", self.manifest, self.binding, env=env).stderr)
        self.assertEqual(self.root.stat().st_mtime_ns, mtime)
        requires_extra = {"format": "hermes.rollout/v2", "sites": [{**site(), "command": "unrecognized"}]}
        self.manifest.write_text(json.dumps(requires_extra), encoding="utf-8")
        self.assertEqual(call("plan", "--manifest", self.manifest, self.binding).returncode, 2)

    def test_installer_set_changed_from_saved_plan(self):
        path, record = self.create()
        record["installers"]["router"] = "0" * 64
        del record["id"]
        canonical = json.dumps(record, sort_keys=True, separators=(",", ":")).encode("ascii")
        record["id"] = hashlib.sha256(canonical).hexdigest()
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(decoded(call("recover", path, self.binding), 1)["reason"], "installer-set-changed")
        self.assertEqual(decoded(call("drill", path, "--after", 1), 1)["reason"], "installer-set-changed")

    def test_nonregular_slot_and_ancestor_fail_closed(self):
        backup = (self.root / BASE).with_name("base.py.bak-pre-debouncefifo")
        backup.mkdir()
        _, record = self.create(expected=1)
        self.assertEqual(record["targets"]["alpha"]["debounce"]["error"], "non-regular-input")
        other = self.directory / "outside"
        (self.root / "gateway/platforms").rename(other)
        try:
            (self.root / "gateway/platforms").symlink_to(other, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlinks unavailable to this account")
        _, record = self.create(expected=1)
        self.assertEqual(record["targets"]["alpha"]["debounce"]["error"], "non-directory-or-linked-ancestor")


if __name__ == "__main__":
    unittest.main()
