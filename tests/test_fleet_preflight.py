import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_installer_status import DEBOUNCE, ROUTER, ROOT, unpatched

class FleetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.base = self.root / 'gateway/platforms/base.py'
        self.base.parent.mkdir(parents=True)
        self.base.write_text(unpatched(DEBOUNCE), encoding='utf-8')
        (self.root / 'gateway/run.py').write_text(unpatched(ROUTER), encoding='utf-8')

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT/'tools/fleet_preflight.py'),
                               'alpha='+str(self.root), *args], capture_output=True, text=True)

    def test_profiles_scope_capacity_pin_and_redaction(self):
        r = self.run_cli('--expect','base','--format','json','--min-free-slots','8')
        self.assertEqual(r.returncode,0,r.stderr+r.stdout)
        j = json.loads(r.stdout)
        self.assertEqual(j['summary']['states'], {'UNPATCHED':2})
        self.assertNotIn(str(self.root), r.stdout)
        self.assertEqual(self.run_cli('--expect','fifo','--require-pinned').returncode,1)
        r = self.run_cli('--patch','router','--expect','fifo','--format','jsonl')
        self.assertEqual(r.returncode,0)
        self.assertEqual(len(r.stdout.splitlines()),2)
        self.base.with_name('base.py.bak-pre-debouncefifo').write_bytes(b'copy')
        r = self.run_cli('--patch','debounce','--min-free-slots','8')
        self.assertEqual(r.returncode,1,r.stdout)

    def test_unavailable_baseline_requires_explicit_null_digest(self):
        self.base.unlink()
        baseline = self.root / 'unavailable.json'
        report = json.loads(self.run_cli('--patch', 'debounce', '--format', 'json').stdout)
        args = ('--patch', 'debounce', '--baseline', str(baseline), '--format', 'json')
        self.assertIsNone(report['targets'][0]['sha256'])
        baseline.write_text(json.dumps(report), encoding='utf-8')
        replay = self.run_cli(*args)
        self.assertEqual(replay.returncode, 1)
        self.assertEqual(json.loads(replay.stdout)['summary']['changed'], 0)

        del report['targets'][0]['sha256']
        baseline.write_text(json.dumps(report), encoding='utf-8')
        refused = self.run_cli(*args)
        self.assertEqual(refused.returncode, 2)
        self.assertIn('cannot read a valid fleet baseline', refused.stderr)
        self.assertNotIn('Traceback', refused.stderr)

    def test_changes_partial_failure_and_invalid_baseline(self):
        baseline = self.root/'baseline.json'
        baseline.write_text(self.run_cli('--format','json').stdout, encoding='utf-8')
        self.assertEqual(self.run_cli('--baseline',str(baseline),'--fail-on-drift').returncode,0)
        self.base.write_text(self.base.read_text(encoding='utf-8')+'\n', encoding='utf-8')
        r = self.run_cli('--baseline',str(baseline),'--fail-on-drift')
        self.assertEqual(r.returncode,1)
        self.assertIn('changes=sha256', r.stdout)
        self.base.unlink()
        r=self.run_cli('missing='+str(self.root/'nope'),'--format','json')
        self.assertEqual(json.loads(r.stdout)['summary']['blocked'],3)
        self.assertEqual(self.run_cli('--baseline',str(baseline),'--patch','router').returncode,2)
        self.assertEqual(self.run_cli('--fail-on-drift').returncode,2)
        self.assertEqual(self.run_cli('alpha=duplicate').returncode,2)
        baseline.write_text('{}', encoding='utf-8')
        self.assertEqual(self.run_cli('--baseline',str(baseline)).returncode,2)

if __name__ == '__main__':
    unittest.main()
