"""Run an explicit GUI selection inside a creation-time Windows Job, retaining partial evidence.

The caller supplies the useful wall-time budget. A separate 15 s cleanup window covers context, engine and
browser release (5 s each). Only the owned Job can be terminated; no PID lookup or process-name kill is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
# Reuse the qualified creation-time Job primitive for this synthetic test-worker root only.
# No production launch path or process-control implementation is changed.
from pecunia.update_process_windows import WorkerProcess

def write(path,value):
    with path.open('x',encoding='utf-8',newline='\n') as file:
        json.dump(value,file,indent=2);file.write('\n');file.flush();os.fsync(file.fileno())

def supervise(files,directory,seconds,pattern=None,test_ms=120000,cleanup_seconds=15):
    if not math.isfinite(seconds) or seconds<=0 or not math.isfinite(cleanup_seconds) or cleanup_seconds<=0 or test_ms<=0:
        raise ValueError('Execution and cleanup budgets must be finite and positive')
    directory=Path(os.path.abspath(directory))
    if not directory.is_relative_to(ROOT/'.local'):
        raise ValueError('Evidence must stay inside the private .local folder')
    for parent in (directory,*directory.parents):
        if parent==ROOT:break
        if parent.exists() and (parent.is_symlink() or parent.is_junction()):
            raise ValueError('Evidence must not traverse a reparse point')
    directory.mkdir(parents=True,exist_ok=False)
    selected=[str((ROOT/name).resolve()) for name in files]
    for file in selected:
        if not Path(file).is_relative_to(ROOT/'tests') or not Path(file).is_file():
            raise ValueError('Use explicit repository test files')
    sources={}
    for folder in ('web','tests','scripts'):
        for path in (ROOT/folder).rglob('*'):
            if path.is_file() and (folder=='web' or path.suffix in ('.js','.cjs','.py','.ps1','.css','.html','.json')):
                sources[path.relative_to(ROOT).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    primitive=ROOT/'pecunia/update_process_windows.py'
    sources['pecunia/update_process_windows.py']=hashlib.sha256(primitive.read_bytes()).hexdigest()
    write(directory/'source.json',{'files':sources})
    write(directory/'selection.json',{'files':selected,'pattern':pattern,'test_ms':test_ms})
    environment=dict(os.environ)
    environment.pop('NODE_TEST_CONTEXT',None)
    environment['PECUNIA_GUI_EVIDENCE']=str(directory/'artifacts')
    environment['PLAYWRIGHT_BROWSERS_PATH']=str(ROOT/'.local/gui-tooling-1.65.2/ms-playwright')
    executable=shutil.which('node')
    if executable is None:raise RuntimeError('Node is unavailable')
    state={'status':'RUNNING','seconds':seconds,'cleanup_seconds':cleanup_seconds,'test_ms':test_ms}
    write(directory/'supervisor-start.json',state)
    child=None;started=time.monotonic();timed_out=False;forced=False;complete=None;events=[]
    try:
        child=WorkerProcess([executable,str(ROOT/'tests/gui_run.cjs'),str(directory)],ROOT,environment)
        state['root_pid']=child.pid
        while not child.wait(.1):
            if time.monotonic()-started>=seconds:
                timed_out=True
                write(directory/'stop',{'reason':'useful time budget exhausted'})
                break
        if timed_out:child.wait(cleanup_seconds)
        state['root_exited']=child.wait(0)
        state['active_before_collection']=child.active_processes()
        state['exit_code']=child.exit_code() if state['root_exited'] else None
        forced=state['active_before_collection']>0
        state['termination_signal']='TerminateJobObject(exit_code=1)' if forced else None
        if forced:
            # Retain the actual root exit code before the existing collector releases its process handle.
            if not child._kernel.TerminateJobObject(child.job,1):
                raise OSError('Synthetic Job termination failed')
            if child.wait(2):state['exit_code']=child.exit_code()
        child.close() # Confirms all descendants collected, or raises; never infer collection from root exit.
        state['active_after_collection']=0
    except BaseException as error:
        state['supervisor_error']={'type':type(error).__name__,'message':str(error)}
        raise
    finally:
        if child is not None and child.job is not None:
            try:
                child.close()
                state['active_after_collection']=0
            except BaseException as error:
                state['collection_error']={'type':type(error).__name__,'message':str(error)}
                state['active_after_collection']='unknown'
        log=directory/'events.jsonl'
        if log.exists():
            for line in log.read_text(encoding='utf-8').splitlines():
                try:events.append(json.loads(line))
                except json.JSONDecodeError:break # An interrupted trailing record is not a completed result.
        complete=next((event for event in reversed(events) if event['type']=='runner:complete'),None)
        state.update({'forced_collection':forced,'elapsed_seconds':round(time.monotonic()-started,3),
          'last_progress':events[-1] if events else None,
          'completed_cases':[event for event in events if event.get('is_case') and not event.get('skip') and not event.get('todo') and event['type'] in ('test:pass','test:fail')],
          'missing_cases':'Not inferred: consult queued events and native output; unobserved cases have no result'})
        state['status']='FAIL' if 'collection_error' in state else 'TIMEOUT/ABORTED' if timed_out else 'FAIL' if forced or 'supervisor_error' in state else complete['status'] if complete else 'FAIL'
        if state.get('exit_code')!=0 and state['status']=='PASS':state['status']='FAIL'
        try:write(directory/'result.json',state)
        except OSError:
            print(json.dumps({'evidence_write_failed':True,'supervisor_state':state}),file=sys.stderr)
            raise
    return state

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory',type=Path,required=True)
    parser.add_argument('--seconds',type=float,required=True)
    parser.add_argument('--pattern')
    parser.add_argument('--test-ms',type=int,default=120000)
    parser.add_argument('files',nargs='+')
    args=parser.parse_args()
    if args.seconds<=0 or args.test_ms<=0:parser.error('Budgets must be positive')
    try:
        result=supervise(args.files,args.directory,args.seconds,args.pattern,args.test_ms)
    except BaseException as error:
        print('GUI supervision failed: '+str(error),file=sys.stderr)
        return 1
    print(json.dumps({'status':result['status'],'elapsed_seconds':result['elapsed_seconds'],
      'completed_cases':len(result['completed_cases']),'forced_collection':result['forced_collection']}))
    return 0 if result['status']=='PASS' else 3 if result['status']=='NOT-RUN' else 1

if __name__=='__main__':raise SystemExit(main())
