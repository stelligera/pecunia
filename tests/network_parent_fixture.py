"""Crash only this synthetic controller; it has no financial resources."""
import json
import os
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from pecunia import update_process_windows as native
from pecunia.update_network import worker_environment

phase = sys.argv[1]
folder = Path.cwd()
original = native.kernel
def publish(pid):
    (folder/"parent-result.json").write_text(json.dumps({"phase":phase,"pid":pid}),encoding="ascii",newline="\n")
class ObservedKernel:
    def __init__(self):
        self.actual=original()
    def __getattr__(self,name):
        return getattr(self.actual,name)
    def CreateProcessW(self,*arguments):
        if phase=="before":
            publish(None)
            os._exit(23)
        result=self.actual.CreateProcessW(*arguments)
        if result and phase=="created":
            publish(arguments[-1]._obj.pid)
            os._exit(23)
        return result
native.kernel=ObservedKernel
child=native.WorkerProcess([getattr(sys,"_base_executable",sys.executable),"-I","-B",str(Path(__file__).with_name("network_worker_fixture.py")),"hold"],
                          folder,worker_environment())
publish(child.pid)
if phase=="active":
    end=time.monotonic()+5
    while not (folder/"entered").exists():
        if time.monotonic()>end:
            raise RuntimeError("Child startup not observed")
        child.wait(0.01)
    os._exit(23)
raise RuntimeError("Unknown synthetic phase")
