"""The optional transcript workflow must not create or alter user databases."""
from pathlib import Path
import json
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
import unittest


SCANNER = Path(__file__).with_name("test_classifier.py")


def scan(path):
    return subprocess.run([sys.executable, str(SCANNER), "--db", str(path)],
                          capture_output=True, text=True, check=False)


class TranscriptScanTests(unittest.TestCase):
    def transcript(self, root, name, messages):
        path = Path(root) / name
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE messages(role, content)")
            db.executemany("INSERT INTO messages VALUES (?, ?)", [("user", m) for m in messages])
            db.execute("INSERT INTO messages VALUES ('assistant', 'not-a-user')")
            db.commit()
        return path

    def report(self, path, *args, code=0):
        result = subprocess.run([sys.executable, str(SCANNER), "--db", str(path), "--report-json", *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("secret-marker", result.stdout + result.stderr)
        return json.loads(result.stdout) if code != 2 else None

    def fleet(self, directory, *args, code=0):
        tool = SCANNER.parent.parent / "tools" / "transcript_report.py"
        result = subprocess.run([sys.executable, str(tool.resolve()), *args], cwd=directory,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        if code == 2:
            self.assertEqual(result.stdout, "")
            return
        return json.loads(result.stdout)

    def test_minimum_usable_is_per_site_and_snapshot_after_renames(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "old", 1, 1)
            self.save_counts(td, "new", 1, 4)
            self.save_counts(td, "small", 0, 2)
            args = ["--prior", "old", "old", "--site", "A", "new", "--rename-site", "old", "A",
                    "--site", "B", "small"]
            result = self.fleet(td, *args, "--min-site-usable", "4", code=1)
            self.assertEqual(result["sample_shortfalls"], {"current": {"B": 2}, "prior": {"A": 3}})
            self.assertTrue(self.fleet(td, *args, "--min-site-usable", "1")["ok"])
            self.fleet(td, *args, "--min-site-usable", "0", code=2)

    def test_queue_growth_bounds_match_every_completion_of_two_snapshots(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "a", 1, 2)
            self.save_counts(td, "b", 3, 4)
            args = ["--prior", "A", "a", "--site", "A", "b", "--max-queue-increase"]
            result = self.fleet(td, *args, "20", code=1)["queue_increase"]
            points = [100 * (now / 5 - before / 3) for before in (1, 2) for now in (3, 4)]
            self.assertEqual(result["lower_points"], round(min(points), 6))
            self.assertEqual(result["upper_points"], round(max(points), 6))
            self.assertEqual(result["decision"], "indeterminate")
            self.assertEqual(self.fleet(td, *args, "46.666667")["queue_increase"]["decision"], "met")
            self.fleet(td, *args, "46.666666", code=1)
            self.fleet(td, "--site", "A", "b", "--max-queue-increase", "20", code=2)
            self.save_counts(td, "b", 3, 4, ok=False)
            self.assertFalse(self.fleet(td, *args, "100", code=1)["ok"])

    def test_volume_mix_can_hide_a_rate_increase_after_site_changes(self):
        with tempfile.TemporaryDirectory() as td:
            for name, q, n in (("a", 72, 90), ("b", 1, 10), ("c", 9, 10), ("d", 18, 90), ("gone", 1, 1)):
                self.save_counts(td, name, q, n)
            args = ["--prior", "old", "a", "--prior", "B", "b", "--prior", "X", "gone", "--matched-queue"]
            result = self.fleet(td, *args, "--site", "A", "c", "--site", "B", "d", "--rename-site", "old", "A")
            pair = result["matched_queue"]
            self.assertTrue(pair["direction_reversed"])
            self.assertEqual(pair["rate_effect_points"], 10)
            self.assertEqual(pair["mix_effect_points"], -56)
            self.assertEqual(pair["shift_points"], -46)
            same = self.fleet(td, *args, "--site", "B", "b")["matched_queue"]
            self.assertIs(same["direction_reversed"], False)
            empty = self.fleet(td, *args, "--site", "Y", "b", code=1)["matched_queue"]
            self.assertIsNone(empty["direction_reversed"])

    def test_resolving_unknown_rows_can_prove_either_side_of_a_limit(self):
        with tempfile.TemporaryDirectory() as td:
            counts = dict(queued=3, background=3, usable=6, user_rows=10, blank=3, nontext=1)
            (Path(td) / "partial").write_text(json.dumps(dict(ok=True, current=counts)), encoding="utf-8")
            for cap, meet, exceed in (("29.99", None, 0), ("30", 4, 1), ("50", 2, 3),
                                      ("69.999999", 1, 4), ("70", 0, None)):
                result = self.fleet(td, "--site", "A", "partial", "--queue-ceiling", cap,
                                    "--site-queue-ceiling", cap, code=0 if meet == 0 else 1)
                for row in [result["queue_ceiling"], result["site_queue_ceilings"]["A"]]:
                    self.assertEqual(row["background_needed_to_meet"], meet)
                    self.assertEqual(row["queued_needed_to_exceed"], exceed)

    def test_matched_queue_uses_each_period_volume_and_excludes_empty_pairs(self):
        with tempfile.TemporaryDirectory() as td:
            for name, q, n in (("a0", 1, 10), ("a", 2, 10), ("b0", 0, 10), ("b", 7, 20),
                               ("lost", 90, 90), ("new", 0, 90), ("zero", 0, 0)):
                self.save_counts(td, name, q, n)
            args = ["--prior", "Old", "a0", "--prior", "B", "b0", "--site", "A", "a", "--site", "B", "b",
                    "--rename-site", "Old", "A", "--prior", "X", "lost", "--site", "Y", "new"]
            result = self.fleet(td, *args, "--matched-queue")
            summary = result.pop("matched_queue")
            self.assertEqual(result, self.fleet(td, *args))
            self.assertEqual(summary["included"], ["A", "B"])
            self.assertEqual(summary["excluded"], ["X", "Y"])
            self.assertEqual(summary["prior"], {"queued": 1, "usable": 20, "percent": 5})
            self.assertEqual(summary["current"], {"queued": 9, "usable": 30, "percent": 30})
            self.assertEqual(summary["shift_points"], 25)
            no_pair = self.fleet(td, "--prior", "A", "a0", "--site", "A", "zero", "--matched-queue", code=1)
            self.assertIsNone(no_pair["matched_queue"]["shift_points"])
            self.fleet(td, "--site", "A", "a", "--matched-queue", code=2)

    def test_site_coverage_compares_before_rounding_and_keeps_other_checks(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "partial", 1, 2)
            self.save_counts(td, "large", 0, 99)
            args = ["--site", "A", "partial", "--site", "B", "large", "--min-site-coverage"]
            self.fleet(td, *args, "66.666666")
            report = self.fleet(td, *args, "66.666667", code=1)
            self.assertEqual(report["site_coverage"]["below"], ["A"])
            self.assertEqual(report["site_coverage"]["usable_percent"]["A"], 66.666667)
            self.fleet(td, *args, "0", "--queue-ceiling", "0", code=1)
            self.save_counts(td, "large", 0, 99, ok=False)
            self.fleet(td, *args, "0", code=1)
            self.fleet(td, *args, "101", code=2)

    def test_paired_coverage_checks_both_periods_after_renames(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "thin", 0, 1)
            self.save_counts(td, "enough", 0, 4)
            args = ["--prior", "old", "thin", "--site", "B", "enough", "--rename-site", "old", "B",
                    "--min-site-coverage", "80", "--matched-queue"]
            self.assertNotIn("paired_coverage", self.fleet(td, *args))
            report = self.fleet(td, *args, "--min-paired-coverage", "80", code=1)
            coverage = report["paired_coverage"]
            self.assertEqual(coverage["prior"]["below"], ["B"])
            self.assertEqual(coverage["prior"]["usable_percent"], {"B": 50})
            self.assertEqual(coverage["current"]["usable_percent"], {"B": 80})
            self.assertEqual(report["matched_queue"]["included"], ["B"])
            self.fleet(td, *args, "--min-paired-coverage", "50")
            self.save_counts(td, "thin", 0, 2)
            self.fleet(td, *args, "--min-paired-coverage", "66.666667", code=1)
            self.fleet(td, *args, "--min-paired-coverage", "66.666666")
            self.save_counts(td, "enough", 0, 4, ok=False)
            self.fleet(td, *args, "--min-paired-coverage", "50", code=1)

    def test_paired_coverage_requires_a_denominator_on_each_side(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "one", 0, 4)
            self.save_counts(td, "two", 0, 1)
            empty = dict(user_rows=0, usable=0, blank=0, nontext=0, background=0, queued=0)
            (Path(td) / "empty").write_text(json.dumps(dict(current=empty, ok=True)), encoding="utf-8")
            args = ["--prior", "A", "one", "--prior", "B", "empty", "--site", "B", "two", "--site", "C", "one"]
            check = self.fleet(td, *args, "--min-paired-coverage", "80", code=1)["paired_coverage"]
            self.assertEqual(check["prior"]["unavailable"], ["B", "C"])
            self.assertEqual(check["current"]["unavailable"], ["A"])
            self.assertEqual(check["current"]["below"], ["B"])
            self.fleet(td, *args, "--min-paired-coverage", "0", code=1)
            self.fleet(td, "--site", "A", "one", "--min-paired-coverage", "80", code=2)
            self.fleet(td, *args, "--min-paired-coverage", "101", code=2)

    def test_standardized_queue_controls_for_volume_mix(self):
        with tempfile.TemporaryDirectory() as td:
            for name, queued, usable in (("a0", 8, 10), ("b0", 18, 90), ("a", 63, 90), ("b", 1, 10)):
                self.save_counts(td, name, queued, usable)
            args = ["--prior", "A", "a0", "--prior", "B", "b0", "--site", "A", "a", "--standardize-queue"]
            result = self.fleet(td, *args, "--site", "B", "b")
            self.assertEqual(result["current"]["queued"], 64)
            self.assertEqual(result["standardized_queue"]["current_percent"], 16)
            self.assertEqual(result["standardized_queue"]["shift_points"], -10)
            self.assertEqual(self.fleet(td, *args, code=1)["standardized_queue"]["unavailable"], ["B"])
            self.fleet(td, "--site", "A", "a", "--standardize-queue", code=2)

    def test_explain_queue_changes_separates_volume_rates_and_unpaired_sites(self):
        with tempfile.TemporaryDirectory() as td:
            for name, queued, usable in (("a0", 8, 10), ("b0", 18, 90), ("a", 63, 90), ("b", 1, 10),
                                         ("lost", 4, 8), ("new", 7, 9), ("empty", 0, 0), ("z", 1, 3)):
                self.save_counts(td, name, queued, usable)
            args = ["--prior", "A", "a0", "--prior", "B", "b0", "--site", "A", "a", "--site", "B", "b"]
            self.assertNotIn("queue_change", self.fleet(td, *args))
            report = self.fleet(td, *args, "--explain-queue-change", "--standardize-queue")["queue_change"]
            self.assertEqual((report["rate_effect"], report["volume_effect"], report["queued_change"]), (-10, 48, 38))
            self.assertEqual(report["sites"]["A"]["rate_effect"], -1)
            self.assertEqual(report["sites"]["B"]["volume_effect"], -8)
            extra = self.fleet(td, *args, "--explain-queue-change", "--prior", "lost", "lost",
                               "--site", "new", "new", "--prior", "Z", "empty", "--site", "Z", "z")["queue_change"]
            self.assertEqual((extra["unpaired_change"], extra["queued_change"]), (4, 42))
            self.assertEqual(extra["sites"]["Z"]["status"], "no-rate")
            self.assertIsNone(extra["sites"]["lost"]["volume_effect"])
            self.fleet(td, "--site", "A", "a", "--explain-queue-change", code=2)

    def test_queue_ceiling_includes_unclassified_user_rows(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "capture", 2, 3)
            args = ["--site", "A", "capture", "--queue-ceiling"]
            for limit, status in (("49", "exceeded"), ("50", "indeterminate"), ("75", "met")):
                result = self.fleet(td, *args, limit, code=0 if status == "met" else 1)
                bounds = result["queue_ceiling"]
                self.assertEqual((bounds["lower_percent"], bounds["upper_percent"]), (50, 75))
                self.assertEqual(bounds["decision"], status)
            self.fleet(td, *args, "100.1", code=2)

    def test_site_ceiling_keeps_small_sites_visible(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "east", 0, 89)
            self.save_counts(td, "west", 9, 9)
            args = ["--site", "E", "east", "--site", "W", "west", "--queue-ceiling", "11"]
            self.assertNotIn("site_queue_ceilings", self.fleet(td, *args))
            report = self.fleet(td, *args, "--site-queue-ceiling", "11", code=1)
            self.assertEqual(report["queue_ceiling"]["decision"], "met")
            self.assertEqual(report["site_queue_ceilings"]["E"]["decision"], "met")
            self.assertEqual(report["site_queue_ceilings"]["W"]["decision"], "exceeded")
            self.assertEqual(self.fleet(td, *args, "--site-queue-ceiling", "90", code=1)
                             ["site_queue_ceilings"]["W"]["decision"], "indeterminate")
            self.fleet(td, *args, "--site-queue-ceiling", "100")
            self.fleet(td, *args, "--site-queue-ceiling", "101", code=2)
            empty = dict(user_rows=0, usable=0, blank=0, nontext=0, background=0, queued=0)
            (Path(td) / "west").write_text(json.dumps(dict(current=empty, ok=True)), encoding="utf-8")
            report = self.fleet(td, *args, "--site-queue-ceiling", "100", code=1)
            self.assertEqual(report["site_queue_ceilings"]["W"]["decision"], "unknown")
            self.save_counts(td, "west", 0, 9, ok=False)
            self.fleet(td, *args, "--site-queue-ceiling", "100", code=1)

    def save_counts(self, td, name, queued, usable, ok=True):
        counts = dict(queued=queued, background=usable - queued, usable=usable,
                      user_rows=usable + 1, nontext=1, blank=0)
        (Path(td) / name).write_text(json.dumps(dict(current=counts, ok=ok)), encoding="utf-8")

    def test_site_rename_preserves_queue_attribution_and_failed_reports(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "old", 10, 100)
            self.save_counts(td, "new", 9, 30)
            args = ["--prior", "A", "old", "--site", "B", "new", "--rename-site", "A", "B"]
            result = self.fleet(td, *args, "--explain-queue-change", "--standardize-queue")
            self.assertEqual(result["renamed_sites"], {"A": "B"})
            self.assertEqual(result["queue_change"]["unpaired_change"], 0)
            self.assertEqual(result["queue_change"]["sites"]["B"]["rate_effect"], 20)
            self.assertEqual(result["standardized_queue"]["shift_points"], 20)
            self.assertEqual(result["added"] + result["removed"], [])
            for src, dst in [("A", "B"), ("Z", "B"), ("A", "Z")]:
                self.fleet(td, *args, "--rename-site", src, dst, code=2)
            self.save_counts(td, "old", 10, 100, False)
            self.assertEqual(self.fleet(td, *args, code=1)["failed_reports"]["prior"], ["B"])

    def test_site_rate_increase_requires_all_pairs_and_compares_before_rounding(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "old", 0, 20)
            self.save_counts(td, "new", 1, 3)
            self.save_counts(td, "flat", 0, 9)
            args = ["--prior", "A", "old", "--site", "A", "new", "--max-site-increase"]
            report = self.fleet(td, *args, "33.333333", code=1)
            self.assertEqual(report["site_increase"]["exceeded"], ["A"])
            self.fleet(td, *args, "33.333334")
            self.assertEqual(self.fleet(td, *args, "100", "--site", "B", "flat", code=1)
                             ["site_increase"]["unavailable"], ["B"])
            self.save_counts(td, "new", 0, 0)
            self.assertEqual(self.fleet(td, *args, "100", code=1)["site_increase"]["unavailable"], ["A"])
            self.fleet(td, "--site", "A", "new", "--max-site-increase", "0", code=2)

    def test_pool_saved_scans_without_databases(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "one", 0, 1)
            self.save_counts(td, "nine", 9, 9, False)
            pooled = self.fleet(td, "--site", "a", "one", "--site", "b", "nine", code=1)
            self.assertEqual(pooled["current"]["background_percent"], 10)
            self.assertEqual(pooled["current"]["user_rows"], 12)
            self.assertEqual(pooled["failed_reports"], {"current": ["b"]})
            self.assertFalse(pooled["ok"])

    def test_paired_queues_separate_volume_from_share_and_missing_sites(self):
        with tempfile.TemporaryDirectory() as td:
            for key, count in (("a", 1), ("b", 3), ("zero", 0)):
                self.save_counts(td, key, count, 4 if count else 0)
            result = self.fleet(td, "--site", "east", "b", "--site", "west", "a",
                                "--prior", "west", "b", "--prior", "east", "a", "--site", "new", "zero")
            self.assertEqual(result["prior"]["queued"], result["current"]["queued"])
            self.assertEqual(result["increased"], ["east"])
            self.assertEqual(result["queue_changes"], {"east": 2, "west": -2})
            self.assertEqual(result["queue_shift_points"], {"east": 50, "west": -50})
            self.assertEqual(result["added"], ["new"])
            partial = self.fleet(td, "--site", "x", "zero", "--prior", "x", "a")
            self.assertIsNone(partial["queue_shift_points"]["x"])
            self.assertIsNone(partial["current"]["background_percent"])

    def test_ambiguous_or_inconsistent_inputs_have_no_partial_report(self):
        with tempfile.TemporaryDirectory() as td:
            self.save_counts(td, "valid", 0, 1)
            self.save_counts(td, "bool", True, 1)
            self.save_counts(td, "bad", 2, 1)
            for label, name in (("A", "bad"), ("B", "valid"), ("B", "bad"), ("B", "bool")):
                self.fleet(td, "--site", "A", "valid", "--site", label, name, code=2)

    def test_coverage_distinguishes_blanks_and_nontext_and_gates_the_usable_sample(self):
        with tempfile.TemporaryDirectory() as td:
            path = self.transcript(td, "data.db", ["also secret-marker", "  ", None, 42, "also secret-marker"])
            original = path.read_bytes()
            result = self.report(path, "--min-usable", "2")
            self.assertTrue(result["minimum_met"])
            self.assertEqual(result["current"], dict(user_rows=5, usable=2, blank=1, nontext=2,
                                                     queued=2, background=0))
            self.assertFalse(self.report(path, "--min-usable", "3", code=1)["ok"])
            self.report(path, "--min-usable", "0", code=2)
            self.assertEqual(path.read_bytes(), original)

    def test_shift_limits_use_exact_fractions_and_require_two_denominators(self):
        with tempfile.TemporaryDirectory() as td:
            bg, queued = "what is the population of Ulaanbaatar today", "also secret-marker"
            prior = self.transcript(td, "prior #.db", [bg, queued, queued])
            now = self.transcript(td, "now.db", [bg, bg, queued])
            empty = self.transcript(td, "empty.db", [])
            args = ["--baseline-db", str(prior), "--max-shift-points"]
            result = self.report(now, *args, "33.33", code=1)
            self.assertFalse(result["within_limit"])
            self.assertEqual(result["shift_points"], 33.333333)
            self.assertTrue(self.report(now, *args, "33.34")["within_limit"])
            self.assertIsNone(self.report(empty, *args, "100", code=1)["shift_points"])
            self.report(now, "--max-shift-points", "5", code=2)
            self.report(now, *args, "-1", code=2)

    def test_streamed_counts_preserve_source_and_do_not_print_messages(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "transcript #100%.db"
            with sqlite3.connect(target) as db:
                db.execute("CREATE TABLE messages(role, content)")
                db.executemany("INSERT INTO messages VALUES (?, ?)", [
                    ("user", "What are the principal benefits of solar energy?"),
                    ("user", "also secret-transcript-marker"), ("assistant", "ignore"),
                    ("user", None), ("user", " "), ("user", 42)])
            db.close()
            before = target.read_bytes()
            result = scan(target)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("YOUR TRANSCRIPT: n=2", result.stdout)
            self.assertIn("background (independent): 1 (50.0%)", result.stdout)
            self.assertNotIn("secret-transcript-marker", result.stdout + result.stderr)
            self.assertEqual(target.read_bytes(), before)
            self.assertEqual(list(Path(td).iterdir()), [target])

    def test_empty_transcript_reports_zero_queued(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "empty.db"
            with sqlite3.connect(target) as db:
                db.execute("CREATE TABLE messages(role, content)")
            db.close()
            result = scan(target)
            self.assertEqual(result.returncode, 0)
            self.assertIn("stay queued (dependent) : 0 (0.0%)", result.stdout)

    def test_missing_database_is_not_created(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "missing.db"
            self.assertEqual(scan(target).returncode, 2)
            self.assertFalse(target.exists())

    def test_missing_db_argument_has_usage_error_without_traceback(self):
        result = subprocess.run([sys.executable, str(SCANNER), "--db"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
