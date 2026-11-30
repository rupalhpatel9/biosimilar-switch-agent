"""Offline tests for background ingestion jobs (Phase 5.7) with a stand-in job script.

  .venv/bin/python -m unittest tests.test_orchestrator_jobs -v
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from switchagent.orchestrator import jobs  # noqa: E402

STANDIN = '''import json, os, sys, time
from pathlib import Path
p = Path(os.environ["JOBS_DIR"]) / (sys.argv[1] + ".json")
d = json.loads(p.read_text()) if p.exists() else {}
d.update(status="running", pid=os.getpid(), step="ingest"); p.write_text(json.dumps(d))
time.sleep(float(os.environ.get("JOB_SECONDS", "0.6")))
d = json.loads(p.read_text()); d.update(status="done", step="finished", coverage={"chunks": 3}); p.write_text(json.dumps(d))
'''


class TestJobs(unittest.TestCase):
    def setUp(self):
        import os
        self.tmp = Path(tempfile.mkdtemp())
        self.old = (jobs.JOBS, jobs.SCRIPT)
        jobs.JOBS = self.tmp / 'jobs'
        jobs.SCRIPT = self.tmp / 'standin.py'
        jobs.SCRIPT.write_text(STANDIN)
        os.environ['JOBS_DIR'] = str(jobs.JOBS)

    def tearDown(self):
        jobs.JOBS, jobs.SCRIPT = self.old

    def wait(self, family, want, timeout=10):
        t = time.time()
        while time.time() - t < timeout:
            st = jobs.status(family)
            if st and st['status'] == want:
                return st
            time.sleep(0.1)
        self.fail(f'{family} never reached {want}: {jobs.status(family)}')

    def test_start_runs_detached_and_finishes(self):
        self.assertIsNone(jobs.status('adalimumab'))
        st = jobs.start('adalimumab')
        self.assertIn(st['status'], ('starting', 'running'))
        self.assertTrue(st['pid'])
        self.assertEqual(jobs.start('adalimumab')['pid'], st['pid'])            # not started twice
        busy = jobs.start('etanercept')
        self.assertEqual(busy['status'], 'busy')                               # one at a time
        self.assertEqual(busy['running'], 'adalimumab')
        done = self.wait('adalimumab', 'done')
        self.assertEqual(done['coverage'], {'chunks': 3})
        self.assertIn(jobs.start('etanercept')['status'], ('starting', 'running'))
        self.wait('etanercept', 'done')

    def test_dead_process_marked_failed(self):
        jobs.write_status('etanercept', status='running', pid=999999, step='embed')
        st = jobs.status('etanercept')
        self.assertEqual(st['status'], 'failed')
        self.assertIn('ended without finishing', st['error'])


if __name__ == '__main__':
    unittest.main()
