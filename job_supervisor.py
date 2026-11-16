"""Resource-limited Windows jobs for GUI-approved, TRUSTED recipes only.

A Job Object is NOT a sandbox: trusted code can access the network and the user's
files, launch programs and write outside the monitored result directory. This
module enforces process-tree lifetime, CPU/memory, deadlines and observed output
limits, not filesystem/network isolation. Never expose submit as an LLM shell
or installation tool. The GUI owns recipe registration and human approval.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import ctypes
from ctypes import wintypes as w
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import threading
import time
import uuid
from typing import Callable

from input_manifest import InputManifest, ManifestError, _no_links


TERMINAL_STATUSES = frozenset({"passed", "failed", "cancelled", "timeout", "blocked"})
LOG_LIMIT_BYTES = 1_000_000
ARTIFACT_LIMIT_BYTES = 20_000_000
RETENTION_RESULTS = 20
_POLL_SECONDS = 0.03
_SHELLS = {"cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
           "sh", "sh.exe", "bash", "bash.exe", "wscript.exe", "cscript.exe", "mshta.exe"}


@dataclass(frozen=True)
class JobRecipe:
    name: str
    executable: str | Path
    args: tuple[str, ...]
    cwd: Path
    timeout_seconds: float = 300
    memory_mb: int = 2048
    cpu_percent: int = 25

    def __post_init__(self):
        executable = Path(self.executable)
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError("Executable must be an existing absolute file")
        executable = executable.resolve(strict=True)
        if executable.name.casefold() in _SHELLS or executable.suffix.casefold() in {".bat", ".cmd", ".ps1"}:
            raise ValueError("Shell recipes are forbidden")
        cwd = Path(self.cwd).resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("Recipe cwd must be an existing directory")
        if not self.name or len(self.name) > 120:
            raise ValueError("Recipe name is required (maximum 120 characters)")
        if not isinstance(self.args, tuple) or any(not isinstance(x, str) or "\0" in x for x in self.args):
            raise ValueError("Recipe args must be a tuple of strings without NUL")
        if not math.isfinite(self.timeout_seconds) or not 0 < self.timeout_seconds <= 600:
            raise ValueError("Deadline must be positive and at most 600 seconds")
        if not isinstance(self.memory_mb, int) or not 1 <= self.memory_mb <= 2048:
            raise ValueError("Job memory must be between 1 and 2048 MiB")
        if not isinstance(self.cpu_percent, int) or not 1 <= self.cpu_percent <= 25:
            raise ValueError("CPU hard cap must be between 1 and 25 percent")
        object.__setattr__(self, "executable", executable)
        object.__setattr__(self, "cwd", cwd)


@dataclass(frozen=True)
class JobResult:
    id: str
    name: str
    status: str = "pending"
    exitcode: int | None = None
    seconds: float = 0.0
    sha256: str = ""
    manifest_hash: str = ""
    error: str = ""
    snapshot_dir: Path | None = None
    artifact_dir: Path | None = None
    log_path: Path | None = None
    pid: int | None = None


if os.name == "nt":
    ULONG_PTR = ctypes.c_size_t
    SIZE_T = ctypes.c_size_t

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC_LIMITS(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong), ("LimitFlags", w.DWORD),
                    ("MinimumWorkingSetSize", SIZE_T), ("MaximumWorkingSetSize", SIZE_T),
                    ("ActiveProcessLimit", w.DWORD), ("Affinity", ULONG_PTR),
                    ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class _EXTENDED_LIMITS(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _BASIC_LIMITS), ("IoInfo", _IO_COUNTERS),
                    ("ProcessMemoryLimit", SIZE_T), ("JobMemoryLimit", SIZE_T),
                    ("PeakProcessMemoryUsed", SIZE_T), ("PeakJobMemoryUsed", SIZE_T)]

    class _CPU_RATE(ctypes.Structure):
        _fields_ = [("ControlFlags", w.DWORD), ("CpuRate", w.DWORD)]

    class _ACCOUNTING(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                    ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                    ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                    ("TotalPageFaultCount", w.DWORD), ("TotalProcesses", w.DWORD),
                    ("ActiveProcesses", w.DWORD), ("TotalTerminatedProcesses", w.DWORD)]

    class _STARTUPINFO(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR),
                    ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
                    ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
                    ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD),
                    ("dwFillAttribute", w.DWORD), ("dwFlags", w.DWORD),
                    ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
                    ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
                    ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE)]

    class _STARTUPINFOEX(ctypes.Structure):
        _fields_ = [("StartupInfo", _STARTUPINFO), ("lpAttributeList", ctypes.c_void_p)]

    class _PROCESS_INFO(ctypes.Structure):
        _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE),
                    ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", w.BOOL)]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    def _bind(name, args, result=w.BOOL):
        function = getattr(_kernel, name)
        function.argtypes, function.restype = args, result
        return function

    _CreateJobObject = _bind("CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE)
    _SetJobInfo = _bind("SetInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD])
    _QueryJobInfo = _bind("QueryInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p])
    _AssignJob = _bind("AssignProcessToJobObject", [w.HANDLE, w.HANDLE])
    _TerminateJob = _bind("TerminateJobObject", [w.HANDLE, w.UINT])
    _CloseHandle = _bind("CloseHandle", [w.HANDLE])
    _ResumeThread = _bind("ResumeThread", [w.HANDLE], w.DWORD)
    _TerminateProcess = _bind("TerminateProcess", [w.HANDLE, w.UINT])
    _OpenProcess = _bind("OpenProcess", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
    _Wait = _bind("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD)
    _GetExitCode = _bind("GetExitCodeProcess", [w.HANDLE, ctypes.POINTER(w.DWORD)])
    _CreateProcess = _bind("CreateProcessW", [w.LPCWSTR, w.LPWSTR, ctypes.c_void_p,
        ctypes.c_void_p, w.BOOL, w.DWORD, ctypes.c_void_p, w.LPCWSTR,
        ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFO)])
    _CreatePipe = _bind("CreatePipe", [ctypes.POINTER(w.HANDLE), ctypes.POINTER(w.HANDLE),
                                      ctypes.POINTER(_SECURITY_ATTRIBUTES), w.DWORD])
    _SetHandleInfo = _bind("SetHandleInformation", [w.HANDLE, w.DWORD, w.DWORD])
    _CreateFile = _bind("CreateFileW", [w.LPCWSTR, w.DWORD, w.DWORD,
        ctypes.POINTER(_SECURITY_ATTRIBUTES), w.DWORD, w.DWORD, w.HANDLE], w.HANDLE)
    _PeekPipe = _bind("PeekNamedPipe", [w.HANDLE, ctypes.c_void_p, w.DWORD,
        ctypes.c_void_p, ctypes.POINTER(w.DWORD), ctypes.c_void_p])
    _ReadFile = _bind("ReadFile", [w.HANDLE, ctypes.c_void_p, w.DWORD,
                                  ctypes.POINTER(w.DWORD), ctypes.c_void_p])
    _InitAttrs = _bind("InitializeProcThreadAttributeList", [ctypes.c_void_p, w.DWORD,
        w.DWORD, ctypes.POINTER(SIZE_T)])
    _UpdateAttrs = _bind("UpdateProcThreadAttribute", [ctypes.c_void_p, w.DWORD, ULONG_PTR,
        ctypes.c_void_p, SIZE_T, ctypes.c_void_p, ctypes.c_void_p])
    _DeleteAttrs = _bind("DeleteProcThreadAttributeList", [ctypes.c_void_p], None)


def _check(success, operation: str):
    if not success:
        raise OSError(ctypes.get_last_error(), f"Windows operation failed: {operation}")
    return success


class _WindowsJob:
    """No process instruction runs until assignment and all limits succeed."""
    def __init__(self, recipe: JobRecipe, cwd: Path, environment: dict[str, str]):
        if os.name != "nt":
            raise OSError("Windows Job Objects are required; no unconfined fallback")
        self.job = self.process = self.pipe = None
        thread = pipe_write = stdin = None
        attrs = None
        info = _PROCESS_INFO()
        try:
            self.job = _check(_CreateJobObject(None, None), "CreateJobObject")
            limits = _EXTENDED_LIMITS()
            limits.BasicLimitInformation.LimitFlags = 0x2000 | 0x200 | 0x20  # KILL_ON_JOB_CLOSE/JOB_MEMORY/PRIORITY
            limits.BasicLimitInformation.PriorityClass = 0x4000  # BELOW_NORMAL_PRIORITY_CLASS
            limits.JobMemoryLimit = recipe.memory_mb * 1024 * 1024
            _check(_SetJobInfo(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)), "job memory/lifetime/priority")
            cpu = _CPU_RATE(0x1 | 0x4, recipe.cpu_percent * 100)  # ENABLE | HARD_CAP (25%=2500)
            _check(_SetJobInfo(self.job, 15, ctypes.byref(cpu), ctypes.sizeof(cpu)), "CPU hard cap")
            security = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
            read_handle, write_handle = w.HANDLE(), w.HANDLE()
            _check(_CreatePipe(ctypes.byref(read_handle), ctypes.byref(write_handle), ctypes.byref(security), 0), "CreatePipe")
            self.pipe, pipe_write = read_handle.value, write_handle.value
            _check(_SetHandleInfo(self.pipe, 1, 0), "non-inherited reader")
            stdin = _CreateFile("NUL", 0x80000000, 3, ctypes.byref(security), 3, 0, None)
            if stdin == ctypes.c_void_p(-1).value:
                stdin = None
                raise OSError("Cannot open NUL stdin")
            size = SIZE_T()
            _InitAttrs(None, 1, 0, ctypes.byref(size))
            attrs = ctypes.create_string_buffer(size.value)
            _check(_InitAttrs(attrs, 1, 0, ctypes.byref(size)), "InitializeProcThreadAttributeList")
            handles = (w.HANDLE * 2)(stdin, pipe_write)
            _check(_UpdateAttrs(attrs, 0, 0x00020002, handles, ctypes.sizeof(handles), None, None), "inherited handle whitelist")
            startup = _STARTUPINFOEX()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.StartupInfo.dwFlags = 0x100  # STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = stdin
            startup.StartupInfo.hStdOutput = startup.StartupInfo.hStdError = pipe_write
            startup.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(recipe.executable), *recipe.args]))
            env = ctypes.create_unicode_buffer("\0".join(f"{k}={v}" for k, v in sorted(environment.items())) + "\0\0")
            flags = 0x4 | 0x400 | 0x80000 | 0x08000000 | 0x4000  # SUSPENDED/UNICODE/EXTENDED/NO_WINDOW/BELOW_NORMAL
            _check(_CreateProcess(str(recipe.executable), command, None, None, True, flags,
                env, str(cwd), ctypes.byref(startup), ctypes.byref(info)), "CreateProcess suspended")
            self.process, thread = info.hProcess, info.hThread
            self.pid = info.dwProcessId
            # Fail closed: on assignment failure suspended root is terminated, NEVER resumed.
            _check(_AssignJob(self.job, self.process), "AssignProcessToJobObject")
            if _ResumeThread(thread) == 0xFFFFFFFF:
                raise OSError("ResumeThread failed")
        except BaseException:
            if info.hProcess:
                _TerminateProcess(info.hProcess, 1)
                _Wait(info.hProcess, 2000)
            self.close()
            raise
        finally:
            if attrs is not None:
                _DeleteAttrs(attrs)
            for handle in (thread, pipe_write, stdin):
                if handle:
                    _CloseHandle(handle)

    def read_output(self, limit: int) -> bytes:
        chunks = []
        remaining = limit
        while remaining > 0:
            available = w.DWORD()
            if not _PeekPipe(self.pipe, None, 0, None, ctypes.byref(available), None):
                error = ctypes.get_last_error()
                if error in (109, 232):  # broken/closing pipe
                    break
                raise OSError(error, "Cannot inspect job output")
            if not available.value:
                break
            size = min(available.value, remaining, 65536)
            buffer, read = ctypes.create_string_buffer(size), w.DWORD()
            _check(_ReadFile(self.pipe, buffer, size, ctypes.byref(read), None), "ReadFile output")
            if not read.value:
                break
            chunks.append(buffer.raw[:read.value])
            remaining -= read.value
        return b"".join(chunks)

    def poll(self) -> int | None:
        outcome = _Wait(self.process, 0)
        if outcome == 258:
            return None
        if outcome != 0:
            raise OSError("Cannot wait for job root")
        code = w.DWORD()
        _check(_GetExitCode(self.process, ctypes.byref(code)), "GetExitCodeProcess")
        return code.value

    def _member_handles(self) -> list:
        # Take handles before termination: ActiveProcesses can reach zero slightly
        # before the process objects become signalled on Windows.
        capacity = 64
        while capacity <= 65536:
            buffer = ctypes.create_string_buffer(8 + capacity * ctypes.sizeof(ULONG_PTR))
            if _QueryJobInfo(self.job, 3, buffer, ctypes.sizeof(buffer), None):
                count = w.DWORD.from_buffer(buffer, 4).value
                identifiers = (ULONG_PTR * count).from_buffer(buffer, 8)
                handles = []
                for pid in identifiers:
                    handle = _OpenProcess(0x100000, False, pid)  # SYNCHRONIZE only
                    if handle:
                        handles.append(handle)
                return handles
            if ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
                _check(False, "job process identifiers")
            capacity *= 2
        raise OSError("Too many job process identifiers to acknowledge cleanup")

    def terminate(self):
        if self.job:
            handles = self._member_handles()
            try:
                _check(_TerminateJob(self.job, 1), "TerminateJobObject")
                # Capture descendants created between the first query and terminate.
                handles.extend(self._member_handles())
                deadline = time.monotonic() + 2
                while True:
                    accounting = _ACCOUNTING()
                    _check(_QueryJobInfo(self.job, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None), "job active processes")
                    if accounting.ActiveProcesses == 0:
                        break
                    if time.monotonic() >= deadline:
                        raise OSError("Process tree termination not acknowledged within 2 seconds")
                    time.sleep(0.005)
                for handle in [self.process, *handles]:
                    remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
                    if _Wait(handle, remaining_ms) != 0:
                        raise OSError("Process termination handle not signalled within 2 seconds")
            finally:
                for handle in handles:
                    _CloseHandle(handle)

    def close(self):
        # Closing the job always activates KILL_ON_JOB_CLOSE, including error paths.
        for name in ("job", "process", "pipe"):
            handle = getattr(self, name, None)
            if handle:
                _CloseHandle(handle)
                setattr(self, name, None)


def _environment(runtime_dir: Path, snapshot: Path, artifacts: Path) -> dict[str, str]:
    home = runtime_dir / "home"
    for child in (home, home / "AppData" / "Roaming", home / "AppData" / "Local", runtime_dir / "temp"):
        child.mkdir(parents=True, exist_ok=True)
    # Deliberate allowlist, never inherit API/cloud keys, proxies, Python paths, real HOME.
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "COMSPEC") if key in os.environ}
    environment.update({"PATH": str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"),
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData" / "Roaming"),
        "LOCALAPPDATA": str(home / "AppData" / "Local"), "TEMP": str(runtime_dir / "temp"),
        "TMP": str(runtime_dir / "temp"), "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1", "PIP_NO_INDEX": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "JARVIS_SNAPSHOT_DIR": str(snapshot), "JARVIS_ARTIFACT_DIR": str(artifacts)})
    return environment


def _tree_bytes(root: Path) -> int:
    total = 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in [*dirs, *files]:
            path = Path(directory) / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                # Compilers atomically rename short-lived output files between
                # enumeration and stat. Only disappearance is benign; access,
                # link/reparse and other errors still fail closed.
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise OSError("Result contains a link/reparse point")
            if not stat.S_ISDIR(info.st_mode):
                total += info.st_size
    return total


class JobSupervisor:
    """One running and four queued jobs, with a dedicated management thread."""
    def __init__(self, data_dir: str | Path, events: Callable[[JobResult], None] | None = None):
        self.data_dir = Path(os.path.abspath(data_dir))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        _no_links(self.data_dir)
        self.data_dir = self.data_dir.resolve(strict=True)
        self._events = events
        self._condition = threading.Condition(threading.RLock())
        self._jobs: dict[str, JobResult] = {}
        self._recipes: dict[str, tuple[JobRecipe, InputManifest | None]] = {}
        self._cancellations: dict[str, threading.Event] = {}
        self._queue: deque[str] = deque()
        self._finished: deque[str] = deque()
        self._active: str | None = None
        self._closed = False
        self._cleanup_failed = False  # never report inference-safe after unacknowledged cleanup
        self._thread = threading.Thread(target=self._manage, name="jarvis-job-supervisor", daemon=True)
        self._thread.start()

    def _notify(self, result: JobResult):
        if self._events:
            try:
                self._events(result)
            except Exception:
                pass  # GUI callbacks must not kill process supervision.

    def submit(self, recipe: JobRecipe, *, trusted: bool = False,
               manifest: InputManifest | None = None) -> str:
        if not isinstance(recipe, JobRecipe) or (manifest is not None and not isinstance(manifest, InputManifest)):
            raise TypeError("Expected JobRecipe and optional InputManifest")
        identifier = uuid.uuid4().hex
        with self._condition:
            if self._closed:
                raise RuntimeError("Supervisor is closed")
            if self._cleanup_failed:
                raise RuntimeError("Previous process-tree cleanup was not acknowledged; restart supervisor")
            if trusted is not True or os.name != "nt":
                result = JobResult(identifier, recipe.name, "blocked", error=(
                    "Explicit GUI approval of trusted code is required; Job Object is not a sandbox"
                    if trusted is not True else "Windows Job Objects are required"))
                self._jobs[identifier] = result
                self._finished.append(identifier)
                self._retain()
                return identifier
            if len(self._queue) + (self._active is not None) >= 5:
                raise RuntimeError("Job queue full: one running and four queued")
            digest = hashlib.sha256(json.dumps([recipe.name, str(recipe.executable), recipe.args,
                str(recipe.cwd), recipe.timeout_seconds, recipe.memory_mb, recipe.cpu_percent,
                manifest.sha256 if manifest else ""], separators=(",", ":")).encode()).hexdigest()
            self._jobs[identifier] = JobResult(identifier, recipe.name, sha256=digest,
                manifest_hash=manifest.sha256 if manifest else "")
            self._recipes[identifier] = (recipe, manifest)
            self._cancellations[identifier] = threading.Event()
            self._queue.append(identifier)
            self._condition.notify_all()
        return identifier

    def get(self, identifier: str) -> JobResult | None:
        with self._condition:
            return self._jobs.get(identifier)

    def list_jobs(self) -> list[JobResult]:
        with self._condition:
            return list(self._jobs.values())

    def cancel(self, identifier: str) -> bool:
        with self._condition:
            result = self._jobs.get(identifier)
            if result is None or result.status in TERMINAL_STATUSES:
                return False
            self._cancellations[identifier].set()
            if identifier in self._queue:
                self._queue.remove(identifier)
                self._jobs[identifier] = replace(result, status="cancelled")
                self._recipes.pop(identifier, None)
                self._cancellations.pop(identifier, None)
                self._finished.append(identifier)
                self._retain()
            self._condition.notify_all()
            return True

    def cancel_all(self):
        with self._condition:
            for identifier in list(self._queue) + ([self._active] if self._active else []):
                self.cancel(identifier)

    def prepare_interaction(self, timeout: float = 2) -> bool:
        self.cancel_all()
        deadline = time.monotonic() + max(0, timeout)
        with self._condition:
            while self._active is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._condition.wait(remaining)
            return not self._cleanup_failed

    def close(self):
        with self._condition:
            self._closed = True
            self.cancel_all()
            self._condition.notify_all()
        if threading.current_thread() is not self._thread:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                raise RuntimeError("Supervisor did not acknowledge process-tree shutdown")

    def _set(self, identifier, **changes) -> JobResult:
        with self._condition:
            result = replace(self._jobs[identifier], **changes)
            self._jobs[identifier] = result
        self._notify(result)
        return result

    def _retain(self):
        while len(self._finished) > RETENTION_RESULTS:
            identifier = self._finished.popleft()
            # Only an exact UUID directory immediately under our verified root.
            target = self.data_dir / identifier
            try:
                if (len(identifier) != 32 or any(c not in "0123456789abcdef" for c in identifier)
                        or target.parent.resolve(strict=True) != self.data_dir):
                    raise RuntimeError("Refusing unsafe result deletion")
                if target.exists():
                    _no_links(target)
                    _tree_bytes(target)  # refuse reparse/link descendants before deletion
                    if target.resolve(strict=True) != target:
                        raise RuntimeError("Refusing redirected result deletion")
                    shutil.rmtree(target)
            except (OSError, ValueError, RuntimeError):
                # Never follow a suspicious path just to meet retention. Keep its
                # files (manual review), but bound in-memory result history.
                pass
            self._jobs.pop(identifier, None)

    def _manage(self):
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed and not self._queue:
                    return
                identifier = self._queue.popleft()
                self._active = identifier
                recipe, manifest = self._recipes[identifier]
                cancelled = self._cancellations[identifier]
            try:
                self._run(identifier, recipe, manifest, cancelled)
            except Exception as exc:
                self._set(identifier, status="failed", error=f"{type(exc).__name__}: {exc}")
            finally:
                with self._condition:
                    self._active = None
                    self._recipes.pop(identifier, None)
                    self._cancellations.pop(identifier, None)
                    self._finished.append(identifier)
                    try:
                        self._retain()
                    except OSError:
                        pass  # retain suspicious paths rather than deleting them
                    self._condition.notify_all()

    def _run(self, identifier, recipe, manifest, cancelled):
        started = time.monotonic()
        runtime = self.data_dir / identifier
        runtime.mkdir(exist_ok=False)
        snapshot, artifacts, log = runtime / "snapshot", runtime / "artifacts", runtime / "output.log"
        snapshot.mkdir()
        artifacts.mkdir()
        self._set(identifier, snapshot_dir=snapshot, artifact_dir=artifacts, log_path=log)
        if cancelled.is_set():
            self._set(identifier, status="cancelled")
            return
        if manifest:
            manifest.copy_to_snapshot(snapshot)
        if cancelled.is_set():
            self._set(identifier, status="cancelled", seconds=time.monotonic() - started)
            return
        cwd = snapshot if manifest is not None else recipe.cwd
        environment = _environment(runtime, snapshot, artifacts)
        process = None
        status, error, exitcode, output_bytes = "failed", "", None, 0
        try:
            process = _WindowsJob(recipe, cwd, environment)
            self._set(identifier, status="running", pid=process.pid)
            with log.open("xb") as output:
                while True:
                    chunk = process.read_output(LOG_LIMIT_BYTES + 1 - output_bytes)
                    output.write(chunk[:max(0, LOG_LIMIT_BYTES - output_bytes)])
                    output.flush()
                    output_bytes += len(chunk)
                    elapsed = time.monotonic() - started
                    if cancelled.is_set():
                        status = "cancelled"
                        break
                    if elapsed >= recipe.timeout_seconds:
                        status = "timeout"
                        error = "Job deadline exceeded"
                        break
                    if output_bytes > LOG_LIMIT_BYTES:
                        error = "Combined stdout/stderr exceeded 1 MB monitored limit"
                        break
                    tree_size = _tree_bytes(runtime)
                    generated_bytes = max(0, tree_size - (manifest.total_bytes if manifest else 0)
                                          - log.stat().st_size)
                    if generated_bytes > ARTIFACT_LIMIT_BYTES:
                        error = "Artifacts exceeded 20 MB monitored limit (not a Windows disk quota)"
                        break
                    exitcode = process.poll()
                    if exitcode is not None:
                        # One final drain after root exits, bounded even if descendants keep writing.
                        chunk = process.read_output(LOG_LIMIT_BYTES + 1 - output_bytes)
                        output.write(chunk[:max(0, LOG_LIMIT_BYTES - output_bytes)])
                        output_bytes += len(chunk)
                        if output_bytes > LOG_LIMIT_BYTES:
                            error = "Combined stdout/stderr exceeded 1 MB monitored limit"
                        else:
                            status = "passed" if exitcode == 0 else "failed"
                        break
                    cancelled.wait(_POLL_SECONDS)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        finally:
            if process is not None:
                try:
                    process.terminate()
                    if exitcode is None:
                        exitcode = process.poll()
                except Exception as exc:
                    status, error = "failed", f"Process tree cleanup failed: {exc}"
                    with self._condition:
                        self._cleanup_failed = True
                        self.cancel_all()
                finally:
                    process.close()
            if status == "passed":
                try:
                    generated_bytes = max(0, _tree_bytes(runtime)
                        - (manifest.total_bytes if manifest else 0) - log.stat().st_size)
                    if generated_bytes > ARTIFACT_LIMIT_BYTES:
                        status, error = "failed", "Artifacts exceeded 20 MB monitored limit (not a Windows disk quota)"
                except OSError as exc:
                    status, error = "failed", f"Result integrity check failed: {exc}"
            self._set(identifier, status=status, exitcode=exitcode,
                      seconds=time.monotonic() - started, error=error)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
