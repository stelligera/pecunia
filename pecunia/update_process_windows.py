"""Windows lifetime control for the update network worker, never for the application or installer."""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes

SIZE_T = ctypes.c_size_t
HANDLE = wintypes.HANDLE


class BasicLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                ("flags", wintypes.DWORD), ("minimum", SIZE_T), ("maximum", SIZE_T),
                ("active_limit", wintypes.DWORD), ("affinity", SIZE_T),
                ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]


class IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in
                ("read_operations", "write_operations", "other_operations", "read_bytes", "write_bytes", "other_bytes")]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", BasicLimits), ("io", IoCounters), ("process_memory", SIZE_T),
                ("job_memory", SIZE_T), ("peak_process", SIZE_T), ("peak_job", SIZE_T)]


class Accounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_longlong) for name in ("user", "kernel", "period_user", "period_kernel")] + [
        (name, wintypes.DWORD) for name in ("faults", "total", "active", "terminated")]


class StartupInfo(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
                ("title", wintypes.LPWSTR), ("x", wintypes.DWORD), ("y", wintypes.DWORD),
                ("width", wintypes.DWORD), ("height", wintypes.DWORD), ("x_chars", wintypes.DWORD),
                ("y_chars", wintypes.DWORD), ("fill", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("show", wintypes.WORD), ("reserved_size", wintypes.WORD), ("reserved_bytes", ctypes.c_void_p),
                ("stdin", HANDLE), ("stdout", HANDLE), ("stderr", HANDLE)]


class StartupInfoEx(ctypes.Structure):
    _fields_ = [("startup", StartupInfo), ("attributes", ctypes.c_void_p)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


def kernel():
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([ctypes.c_void_p, wintypes.LPCWSTR], HANDLE),
        "QueryInformationJobObject": ([HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p], wintypes.BOOL),
        "SetInformationJobObject": ([HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        "InitializeProcThreadAttributeList": ([ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SIZE_T)], wintypes.BOOL),
        "UpdateProcThreadAttribute": ([ctypes.c_void_p, wintypes.DWORD, SIZE_T, ctypes.c_void_p, SIZE_T,
                                      ctypes.c_void_p, ctypes.c_void_p], wintypes.BOOL),
        "DeleteProcThreadAttributeList": ([ctypes.c_void_p], None),
        "CreateProcessW": ([wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                           wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                           ctypes.POINTER(StartupInfoEx), ctypes.POINTER(ProcessInfo)], wintypes.BOOL),
        "WaitForSingleObject": ([HANDLE, wintypes.DWORD], wintypes.DWORD),
        "GetExitCodeProcess": ([HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
        "TerminateJobObject": ([HANDLE, wintypes.UINT], wintypes.BOOL),
        "CloseHandle": ([HANDLE], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(library, name)
        function.argtypes, function.restype = arguments, result
    return library


def require(result):
    if not result:
        raise OSError(ctypes.get_last_error(), "The network worker could not be controlled")


class WorkerProcess:
    """Assign the child at creation, before its initial thread can run.

    JOB_LIST removes the spawn/assign race. The job handle is not inherited: losing the parent kills the worker,
    including during startup. No handle is inherited, including the job's keep-alive handle.
    """
    def __init__(self, arguments, cwd, environment):
        self._kernel = library = kernel()
        self.process = self.job = None
        attributes = None
        attributes_ready = False
        job = library.CreateJobObjectW(None, None)
        require(job)
        try:
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway
            require(library.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
            size = SIZE_T()
            library.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
            attributes = ctypes.create_string_buffer(size.value)
            require(library.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)))
            attributes_ready = True
            jobs = (HANDLE * 1)(job)
            require(library.UpdateProcThreadAttribute(attributes, 0, 0x2000D, jobs, ctypes.sizeof(jobs), None, None))
            startup = StartupInfoEx()
            startup.startup.cb = ctypes.sizeof(startup)
            startup.attributes = ctypes.cast(attributes, ctypes.c_void_p)
            information = ProcessInfo()
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline(arguments))
            env = ctypes.create_unicode_buffer("".join(name + "=" + value + "\0"
                                                     for name, value in sorted(environment.items())) + "\0")
            # DETACHED_PROCESS avoids allocating even a hidden console host; IPC uses files, not standard handles.
            require(library.CreateProcessW(arguments[0], command, None, None, False,
                                          0x00000008 | 0x00080000 | 0x00000400, env, str(cwd),
                                          ctypes.byref(startup), ctypes.byref(information)))
            # The initial thread is already contained. No parent-death gap or suspended orphan needs repairing.
            library.CloseHandle(information.thread)
            self.process, self.job, self.pid = information.process, job, information.pid
            job = None
        finally:
            if attributes_ready:
                library.DeleteProcThreadAttributeList(attributes)
            if job:
                library.CloseHandle(job)

    def wait(self, seconds):
        result = self._kernel.WaitForSingleObject(self.process, max(0, int(seconds * 1000)))
        if result not in (0, 0x102):
            require(False)
        return result == 0

    def exit_code(self):
        value = wintypes.DWORD()
        require(self._kernel.GetExitCodeProcess(self.process, ctypes.byref(value)))
        return value.value

    def active_processes(self):
        accounting = Accounting()
        require(self._kernel.QueryInformationJobObject(self.job, 1, ctypes.byref(accounting),
                                                       ctypes.sizeof(accounting), None))
        return accounting.active

    def close(self):
        if self.job is None:
            return
        deadline = time.monotonic() + 2.0
        require(self._kernel.TerminateJobObject(self.job, 1))
        if not self.wait(max(0, deadline - time.monotonic())):
            raise OSError("The network worker did not stop")
        while self.active_processes():
            if time.monotonic() >= deadline:
                raise OSError("The network job still owns a process")
            threading.Event().wait(0.01)
        self._kernel.CloseHandle(self.process)
        self._kernel.CloseHandle(self.job)
        self.process = self.job = None
