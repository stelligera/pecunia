"""Synthetic Windows Job and native runner qualification; no personal profiles or network."""
from pathlib import Path
import os,subprocess,sys,tempfile,unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from gui_supervisor import supervise
import gui_supervisor

class SupervisorTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / '.local/tools/test-runs/supervisor'
        parent.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / 'run'

    def test_nonfinite_or_nonpositive_budget_is_refused_before_acquisition(self):
        for seconds in (float('nan'),float('inf'),0,-1):
            with self.assertRaises(ValueError):
                supervise(['tests/gui_preview/supervisor_fixture.cjs'],self.directory,seconds)
            self.assertFalse(self.directory.exists())

    def run_selection(self,pattern,seconds=10):
        return supervise(['tests/gui_preview/supervisor_fixture.cjs'],self.directory,seconds,pattern,test_ms=1000,cleanup_seconds=1)

    def test_valid_selection_has_complete_native_result(self):
        result=self.run_selection('^Synthetic completed checkpoint$')
        self.assertEqual(result['status'],'PASS')
        self.assertEqual(len(result['completed_cases']),1)
        self.assertEqual(result['active_after_collection'],0)
        self.assertFalse(result['forced_collection'])

    def test_empty_selection_is_not_qualification(self):
        result=self.run_selection('^No synthetic test matches this$')
        self.assertEqual(result['status'],'NOT-RUN')
        self.assertEqual(result['completed_cases'],[])
        self.assertEqual(result['active_after_collection'],0)

    def test_forced_collection_keeps_partial_results_and_leaves_unrelated_process_untouched(self):
        # A separate process handle proves the supervisor never selects another process by name or recycled PID.
        sentinel=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],cwd=ROOT)
        try:
            process_class=gui_supervisor.WorkerProcess
            def blocked_root(arguments,cwd,environment):
                # Inject an unresponsive root at the existing process-creation boundary, without a test-only API.
                script="""const fs=require('node:fs'),path=require('node:path'),directory=process.argv[1];
fs.writeFileSync(path.join(directory,'events.jsonl'),JSON.stringify({type:'test:pass',is_case:true,name:'Synthetic completed checkpoint'})+'\\n');
fs.writeFileSync(path.join(directory,'stdout.log'),'Synthetic partial output\\n');
fs.writeFileSync(path.join(directory,'stderr.log'),'');
require('node:child_process').spawn(process.execPath,['-e','setInterval(()=>{},1000)'],{stdio:'ignore'});
Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0);"""
                return process_class([arguments[0],'-e',script,arguments[-1]],cwd,environment)
            with patch.object(gui_supervisor,'WorkerProcess',blocked_root):
                result=self.run_selection(None,seconds=.5)
            self.assertEqual(result['status'],'TIMEOUT/ABORTED')
            self.assertTrue(result['forced_collection'])
            self.assertEqual(result['exit_code'],1)
            self.assertEqual(result['active_after_collection'],0)
            self.assertIsNone(sentinel.poll())
            self.assertTrue(any(event['name']=='Synthetic completed checkpoint' for event in result['completed_cases']))
        finally:
            sentinel.terminate();sentinel.wait(timeout=5)

if __name__=='__main__':unittest.main()
