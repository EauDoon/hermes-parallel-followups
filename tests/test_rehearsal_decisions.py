"""Recheck one reviewable recovery step against independent offline byte images."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_installer_status import DEBOUNCE, ROOT, ROUTER, unpatched
from test_rehearsal import BASE, RUN, call, decoded, inventory, site
from test_rehearsal_handoff import rehash, save


class RecoveryDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage = tempfile.TemporaryDirectory()
        cls.addClassCleanup(storage.cleanup)
        cls.directory = Path(storage.name)
        cls.before = cls.directory / "original"
        for label, ending in (("canary", "\n"), ("group", "\r\n")):
            (cls.before / label / BASE).parent.mkdir(parents=True)
            for target, script in ((BASE, DEBOUNCE), (RUN, ROUTER)):
                (cls.before / label / target).write_bytes(unpatched(script).replace("\n", ending).encode("utf-8"))
        manifest = save(cls.directory / "manifest.json", {"format": "hermes.rollout/v2", "sites": [
            site("canary"), site("group", wave=2)]})
        cls.plan = save(cls.directory / "plan.json", decoded(call("plan", "--manifest", manifest, *cls.bind(cls.before))))
        cls.partial = cls.directory / "partial"
        shutil.copytree(cls.before, cls.partial)
        cls.install(cls.partial, DEBOUNCE, BASE)

    @staticmethod
    def bind(root):
        return ["canary=" + str(root / "canary"), "group=" + str(root / "group")]

    @staticmethod
    def install(root, script, target):
        proc = subprocess.run([sys.executable, "-I", "-B", str(script), str(root / "canary" / target)], capture_output=True)
        if proc.returncode:
            raise AssertionError(proc.stdout)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory_copy = Path(tmp.name)
        self.root = self.directory_copy / "relocated"
        shutil.copytree(self.partial, self.root)
        self.decision = self.directory_copy / "decision.json"

    def prepare(self, direction, *flags, root=None, expected=0):
        result = decoded(call("prepare-recovery", self.plan, "--direction", direction, *flags,
                              *self.bind(root or self.partial)), expected)
        if expected == 0:
            save(self.decision, result)
        return result

    def check(self, direction, *flags, expected=0):
        return decoded(call("check-recovery", self.plan, self.decision, "--direction", direction, *flags,
                            *self.bind(self.root)), expected)

    def test_rollback_recheck_matches_independently_retained_original_and_current_source(self):
        before = inventory(self.root)
        proposed = self.prepare("rollback")
        result = self.check("rollback", "--expect-id", proposed["id"])
        self.assertEqual(result["decision"], "confirmed")
        self.assertEqual(result["next"], proposed["next"])
        step = result["next"]
        target = self.root / "canary" / step["target"]
        retained = self.root / "canary" / step["recovery_file"]
        original = (self.before / "canary" / BASE).read_bytes()
        self.assertEqual(retained.read_bytes(), original)
        self.assertEqual(hashlib.sha256(original).hexdigest(), step["recovery_sha256"])
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), step["source_before_sha256"])
        self.assertEqual(step["expected_sha256"], step["recovery_sha256"])
        self.assertEqual(inventory(self.root), before)
        self.assertNotIn(str(self.directory), self.decision.read_text(encoding="utf-8"))
        self.assertNotIn("resume", result)
        self.assertNotIn("rollback", result)

    def test_forward_result_and_stale_prior_valid_prefix(self):
        proposed = self.prepare("resume")
        checked = self.check("resume")
        self.assertEqual(checked["next"]["patch"], "router")
        self.assertEqual(checked["next"]["source_before_sha256"],
                         hashlib.sha256((self.before / "canary" / RUN).read_bytes()).hexdigest())
        self.install(self.root, ROUTER, RUN)
        self.assertEqual(proposed["next"]["expected_sha256"], hashlib.sha256((self.root / "canary" / RUN).read_bytes()).hexdigest())
        for direction in ("resume", "rollback"):
            self.prepare(direction)
            stale = self.check(direction, expected=1)
            self.assertEqual((stale["reason"], stale["observed_state"]), ("recovery-context-changed", "partial"))
            # A fresh observation recognizes the advanced prefix but does not
            # silently substitute either a new forward step or a different inverse.
            self.assertEqual({(d["label"], d["patch"], d["file"]) for d in stale["differences"]},
                             {("canary", "router", "target"), ("canary", "router", "install1")})
            self.assertNotIn("next", stale)
        fresh = self.prepare("rollback", root=self.root)
        self.assertEqual(fresh["next"]["patch"], "router")

    def test_same_size_replaced_missing_and_unrelated_backup_all_hold(self):
        step = self.prepare("rollback")["next"]
        backup = self.root / "canary" / step["recovery_file"]
        original = backup.read_bytes()
        substituted = bytes(b ^ 1 for b in original)
        backup.write_bytes(substituted)
        altered = self.check("rollback", expected=1)
        change = altered["differences"][0]
        self.assertEqual((change["file"], change["observed"]), ("install1", hashlib.sha256(substituted).hexdigest()))
        backup.unlink()
        self.assertIsNone(self.check("rollback", expected=1)["differences"][0]["observed"])
        backup.write_bytes(original)
        # Drift on a different site and family still invalidates the saved decision.
        (self.root / "group" / RUN).with_name("run.py.bak-pre-overflowrouter.reverse").write_bytes(b"changed")
        result = self.check("rollback", expected=1)
        self.assertNotIn("next", result)
        self.assertEqual([(r["label"], r["patch"], r["file"]) for r in result["differences"]],
                         [("group", "router", "reverse1")])

    def test_intent_wrong_pin_and_ambiguous_backup_do_not_supply_a_step(self):
        self.prepare("resume")
        self.assertEqual(self.check("rollback", expected=1)["reason"], "recovery-intent-changed")
        self.assertEqual(self.check("resume", "--expect-id", "0" * 64, expected=1)["reason"], "expected-decision-id-mismatch")
        router = self.root / "canary" / RUN
        shutil.copyfile(router, router.with_name("run.py.bak-pre-overflowrouter"))
        ambiguous = self.prepare("rollback", root=self.root, expected=1)
        self.assertEqual(ambiguous["reason"], "backup-written-or-target-restored")
        self.assertNotIn("next", ambiguous)
        decision = self.prepare("rollback", "--rollback-started", root=self.root)
        self.assertEqual(decision["next"]["patch"], "debounce")
        self.assertEqual(self.check("rollback", expected=1)["reason"], "recovery-intent-changed")
        self.assertEqual(self.check("rollback", "--rollback-started")["decision"], "confirmed")
        self.assertEqual(call("prepare-recovery", self.plan, "--direction", "resume", "--rollback-started",
                              *self.bind(self.root)).returncode, 2)
        self.assertEqual(self.prepare("rollback", root=self.before, expected=1)["reason"], "no-step-for-direction")

    def test_bounded_untrusted_inputs_plan_binding_and_installer_drift(self):
        proposed = self.prepare("rollback")
        proposed["next"]["recovery_file"] = "../untrusted"
        save(self.decision, proposed)
        self.assertIn("decision-checksum-mismatch", call("check-recovery", self.plan, self.decision, "--direction",
                                                         "rollback", *self.bind(self.root)).stderr)
        save(self.decision, rehash(proposed))
        self.assertIn("decision-inconsistent-with-plan", call("check-recovery", self.plan, self.decision, "--direction",
                                                              "rollback", *self.bind(self.root)).stderr)
        proposed = self.prepare("rollback")
        proposed["plan_id"] = "0" * 64
        save(self.decision, rehash(proposed))
        self.assertIn("decision-plan-mismatch", call("check-recovery", self.plan, self.decision, "--direction",
                                                     "rollback", *self.bind(self.root)).stderr)
        self.decision.write_bytes(b" " * (192 * 1024 + 1))
        self.assertEqual(call("check-recovery", self.plan, self.decision, "--direction", "rollback", *self.bind(self.root)).returncode, 2)
        self.prepare("rollback")
        wrong = json.loads(self.plan.read_bytes())
        wrong["installers"]["router"] = "0" * 64
        other_plan = save(self.directory_copy / "different-tooling.json", rehash(wrong))
        result = decoded(call("check-recovery", other_plan, self.decision, "--direction", "rollback",
                              *self.bind(self.root)), 1)
        self.assertEqual(result["reason"], "installer-set-changed")
        self.assertNotIn("next", result)

    def assess(self, *flags, expected=0):
        report = decoded(call("assess-recovery", self.plan, self.decision, *flags, *self.bind(self.root)), expected)
        self.assertNotIn("next", report)
        self.assertNotIn("resume", report)
        self.assertNotIn("rollback", report)
        return report

    def test_assess_resume_requires_the_exact_source_and_named_backup(self):
        decision = self.prepare("resume")
        self.assertEqual(self.check("resume")["decision"], "confirmed")
        self.assertEqual(self.assess(expected=1)["outcome"], "unchanged")
        self.install(self.root, ROUTER, RUN)
        post = inventory(self.root)
        result = self.assess("--expect-id", decision["id"])
        self.assertEqual((result["outcome"], result["targets_read"]), ("matched-effect", 4))
        self.assertEqual(inventory(self.root), post)
        selected = self.root / "canary" / RUN
        original = (self.before / "canary" / RUN).read_bytes()
        expected = {"install1": hashlib.sha256(original).hexdigest(),
                    "target": hashlib.sha256(selected.read_bytes()).hexdigest()}
        self.assertEqual({d["file"]: d["after"] for d in result["expected_changes"]}, expected)
        self.assertEqual(result["recovery_copy"]["expected"], expected["install1"])
        backup = selected.with_name("run.py.bak-pre-overflowrouter")
        self.assertEqual(backup.read_bytes(), original)
        backup.unlink()
        result = self.assess(expected=1)
        self.assertEqual(result["outcome"], "diverged")
        self.assertEqual([r["file"] for r in result["selected_differences"]], ["install1"])
        self.assertEqual(result["collateral_differences"], [])

    def test_forward_backup_only_and_extra_valid_worker_step(self):
        self.prepare("resume")
        router = self.root / "canary" / RUN
        backup = router.with_name("run.py.bak-pre-overflowrouter")
        shutil.copyfile(router, backup)
        incomplete = self.assess(expected=1)
        self.assertEqual(incomplete["outcome"], "backup-only")
        self.assertEqual([d["file"] for d in incomplete["selected_differences"]], ["target"])
        # Real installer reuses that identical backup and produces the target.
        self.install(self.root, ROUTER, RUN)
        self.assertEqual(self.assess()["outcome"], "matched-effect")
        worker = self.root / "group" / BASE
        applied = subprocess.run([sys.executable, "-I", "-B", str(DEBOUNCE), str(worker)], capture_output=True)
        self.assertEqual(applied.returncode, 0, applied.stdout)
        self.assertEqual(decoded(call("recover", self.plan, *self.bind(self.root)))["completed"], 3)
        extra = self.assess(expected=1)
        self.assertEqual((extra["outcome"], extra["selected_differences"]), ("diverged", []))
        self.assertEqual({(d["label"], d["file"]) for d in extra["collateral_differences"]},
                         {("group", "target"), ("group", "install1")})

    def test_rollback_uses_original_bytes_and_requires_retained_evidence(self):
        step = self.prepare("rollback")["next"]
        target = self.root / "canary" / step["target"]
        saved_copy = self.root / "canary" / step["recovery_file"]
        original = (self.before / "canary" / BASE).read_bytes()
        self.assertEqual(saved_copy.read_bytes(), original)
        target.write_bytes(saved_copy.read_bytes())
        result = self.assess()
        self.assertEqual(result["outcome"], "matched-effect")
        self.assertEqual(result["expected_changes"], [{"file": "target", "before": step["source_before_sha256"],
                                                        "after": hashlib.sha256(original).hexdigest()}])
        saved_copy.write_bytes(bytes(b ^ 1 for b in original))
        result = self.assess(expected=1)
        self.assertEqual(result["outcome"], "diverged")
        self.assertNotEqual(result["recovery_copy"]["expected"], result["recovery_copy"]["observed"])

    def test_assessment_refuses_unavailable_scope_wrong_id_and_forged_record(self):
        packet = self.prepare("rollback")
        target = self.root / "canary" / BASE
        missing = self.root / "group" / RUN
        target.write_bytes((self.before / "canary" / BASE).read_bytes())
        missing.unlink()
        unavailable = self.assess(expected=1)
        self.assertEqual((unavailable["outcome"], unavailable["targets_read"]), ("unavailable", 3))
        self.assertEqual(unavailable["collateral_differences"][0]["reason"], "missing-target")
        self.assertEqual(self.assess("--expect-id", "0" * 64, expected=1)["outcome"], "hold")
        packet["next"]["expected_sha256"] = "0" * 64
        save(self.decision, rehash(packet))
        malformed = call("assess-recovery", self.plan, self.decision, *self.bind(self.root))
        self.assertEqual(malformed.returncode, 2)
        self.assertIn("decision-inconsistent-with-plan", malformed.stderr)

    def run_during_refresh(self, argv, publish):
        """Run the actual CLI parser and readers; only schedule the synthetic publisher."""
        with patch.object(sys, "path", [str(ROOT / "tools"), *sys.path]):
            import rehearse
            import rehearsal_inputs
        original_read = rehearsal_inputs.read_regular
        published = []
        trigger = self.root / "group" / BASE

        def read_while_worker_is_next(path, limit):
            if path == trigger and not published:
                published.append(True)
                publish()
            return original_read(path, limit)

        output = io.StringIO()
        with patch.object(rehearsal_inputs, "read_regular", read_while_worker_is_next), redirect_stdout(output):
            code = rehearse.main(list(map(str, argv)))
        self.assertEqual(published, [True])
        return code, json.loads(output.getvalue())

    def test_spanning_refresh_blocks_a_fleet_image_that_never_existed(self):
        packet = self.prepare("resume")
        self.install(self.root, ROUTER, RUN)
        self.assertEqual(self.assess()["outcome"], "matched-effect")
        canary = self.root / "canary" / RUN
        worker = self.root / "group" / RUN
        correct_canary, correct_worker = canary.read_bytes(), worker.read_bytes()
        worker.write_bytes(correct_worker + b"\n# previous copy")
        pairs = []

        def witness():
            pairs.append((canary.read_bytes() == correct_canary, worker.read_bytes() == correct_worker))

        def publish():
            witness()
            canary.write_bytes(correct_canary + b"\n# next copy")
            witness()
            worker.write_bytes(correct_worker)
            witness()

        args = ["assess-recovery", self.plan, self.decision, "--expect-id", packet["id"], *self.bind(self.root)]
        code, report = self.run_during_refresh(args, publish)
        self.assertEqual(pairs, [(True, False), (False, False), (False, True)])
        self.assertEqual((code, report["outcome"], report["targets_read"]), (1, "unavailable", 3))
        self.assertEqual(report["selected_differences"], [{"label": "canary", "patch": "router", "reason": "input-changed"}])
        self.assertEqual(self.assess(expected=1)["outcome"], "diverged")
        canary.write_bytes(correct_canary)
        self.assertEqual(self.assess()["outcome"], "matched-effect")

    def test_named_recovery_files_checked_across_the_sweeps(self):
        self.prepare("resume")
        self.install(self.root, ROUTER, RUN)
        copy = (self.root / "canary" / RUN).with_name("run.py.bak-pre-overflowrouter")
        contents = copy.read_bytes()
        extra = copy.with_name(copy.name + ".2")
        args = ["assess-recovery", self.plan, self.decision, *self.bind(self.root)]

        def replace_bytes():
            copy.write_bytes(bytes([contents[0] ^ 1]) + contents[1:])

        for change in (replace_bytes, copy.unlink, lambda: extra.write_bytes(b"added")):
            with self.subTest(change=change):
                code, report = self.run_during_refresh(args, change)
                self.assertEqual((code, report["outcome"]), (1, "unavailable"))
                self.assertEqual(report["selected_differences"][0]["reason"], "input-changed")
                self.assertEqual(self.assess(expected=1)["outcome"], "diverged")
                copy.write_bytes(contents)
                extra.unlink(missing_ok=True)
        code, report = self.run_during_refresh(args, lambda: (self.root / "canary" / RUN).unlink())
        self.assertEqual((code, report["selected_differences"][0]["reason"]), (1, "input-changed"))
        self.assertEqual(self.assess(expected=1)["selected_differences"][0]["reason"], "missing-target")

    def test_equal_sampled_bytes_and_untracked_notes_do_not_imply_a_writer_was_inactive(self):
        self.prepare("resume")
        self.install(self.root, ROUTER, RUN)
        canary = self.root / "canary" / RUN
        original = canary.read_bytes()

        def publish_and_restore():
            canary.write_bytes(original + b"\n# temporary copy")
            (self.root / "group" / "operator-note.txt").write_bytes(b"refreshed")
            canary.write_bytes(original)

        args = ["assess-recovery", self.plan, self.decision, *self.bind(self.root)]
        code, report = self.run_during_refresh(args, publish_and_restore)
        self.assertEqual((code, report["outcome"]), (0, "matched-effect"))

    def test_stale_plan_cannot_export_reusable_target_hashes(self):
        canary = self.root / "canary" / RUN
        old = canary.read_bytes()
        args = ["plan", "--manifest", self.directory / "manifest.json", *self.bind(self.root)]
        code, plan = self.run_during_refresh(args, lambda: canary.write_bytes(old + b"\n# republished\n"))
        row = plan["targets"]["canary"]["router"]
        self.assertEqual((code, row["error"], row["before"], row["after"], row["rollback_slot"]),
                         (1, "input-changed", None, None, None))
        blocked = save(self.directory_copy / "blocked.json", plan)
        self.assertFalse(decoded(call("show", blocked), 1)["ready"])
        new = decoded(call(*args))
        self.assertEqual(new["targets"]["canary"]["router"]["before"]["target"],
                         hashlib.sha256(canary.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
