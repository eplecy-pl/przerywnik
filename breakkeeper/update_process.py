"""Native Windows process ownership for update transactions.

The installer is created directly inside a unique kill-on-close Job Object
using PROC_THREAD_ATTRIBUTE_JOB_LIST. This avoids the orphan window that
exists when a process is created first and assigned to a job afterward.

Explicit Setup recovery uses the same atomic adapter with a non-killing Job
and a HANDLE_LIST containing only duplicated verifier file pins and its own
Job handle. The old helper keeps the pins and named Job alive after its
controller closes or times out; normal R8 launches disable handle inheritance.
"""

from __future__ import annotations

import ctypes
import math
import ntpath
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence
from ctypes import wintypes


ERROR_ALREADY_EXISTS = 183
ERROR_FILE_NOT_FOUND = 2
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_INVALID_PARAMETER = 87
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
JOB_OBJECT_QUERY = 0x0004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
DUPLICATE_SAME_ACCESS = 0x00000002
FILE_TYPE_DISK = 1
PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
TH32CS_SNAPPROCESS = 0x00000002
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
INFINITE = 0xFFFFFFFF
STILL_ACTIVE = 259


class UpdateProcessError(RuntimeError):
    """A process could not be safely created, observed, or controlled."""


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    created_filetime: int
    image_absolute: str

    def to_dict(self) -> dict[str, int | str]:
        return {
            "pid": self.pid,
            "created_filetime": self.created_filetime,
            "image_absolute": self.image_absolute,
        }

    @classmethod
    def from_value(cls, value: ProcessIdentity | Mapping[str, object]) -> ProcessIdentity:
        if isinstance(value, cls):
            value = value.to_dict()
        if not isinstance(value, Mapping):
            raise ValueError("Invalid process identity.")
        pid = value.get("pid")
        created = value.get("created_filetime")
        image = value.get("image_absolute")
        if (
            isinstance(pid, bool)
            or not isinstance(pid, int)
            or not 0 < pid <= 0xFFFFFFFF
            or isinstance(created, bool)
            or not isinstance(created, int)
            or created <= 0
            or not isinstance(image, str)
            or not ntpath.isabs(image)
        ):
            raise ValueError("Invalid process identity.")
        return cls(pid, created, image)


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", _STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


def _win32_required() -> None:
    if sys.platform != "win32":
        raise UpdateProcessError("The native update process adapter is supported only on Windows.")


def _kernel32():
    _win32_required()
    try:
        return ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError) as exc:
        raise UpdateProcessError("Windows process APIs are unavailable.") from exc


def _handle_value(handle) -> int | None:  # noqa: ANN001
    return handle if isinstance(handle, int) else getattr(handle, "value", None)


def _winerror(message: str) -> UpdateProcessError:
    return UpdateProcessError(f"{message} (Windows error {ctypes.get_last_error()}).")


def _set_prototypes(kernel32) -> None:  # noqa: ANN001
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.OpenJobObjectW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenJobObjectW.restype = wintypes.HANDLE
    kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
        ctypes.POINTER(_FILETIME),
    ]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
                                        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD,
                                        wintypes.BOOL, wintypes.DWORD]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    kernel32.GetFileType.argtypes = [wintypes.HANDLE]
    kernel32.GetFileType.restype = wintypes.DWORD
    kernel32.GetCurrentProcessId.argtypes = []
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL


def _filetime_value(value: _FILETIME) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


def _process_image(kernel32, process_handle: int) -> str:  # noqa: ANN001
    buffer = ctypes.create_unicode_buffer(32768)
    length = wintypes.DWORD(len(buffer))
    if not kernel32.QueryFullProcessImageNameW(process_handle, 0, buffer, ctypes.byref(length)):
        raise _winerror("Could not query process image path")
    image = buffer.value
    if not image or not ntpath.isabs(image):
        raise UpdateProcessError("Windows returned a non-absolute process image path.")
    return ntpath.normpath(image)


def _creation_filetime(kernel32, process_handle: int) -> int:  # noqa: ANN001
    created, exited, kernel_time, user_time = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
    if not kernel32.GetProcessTimes(
        process_handle,
        ctypes.byref(created),
        ctypes.byref(exited),
        ctypes.byref(kernel_time),
        ctypes.byref(user_time),
    ):
        raise _winerror("Could not query process creation time")
    return _filetime_value(created)


def _job_active_processes(kernel32, job_handle: int) -> int:  # noqa: ANN001
    info = _JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    returned = wintypes.DWORD()
    if not kernel32.QueryInformationJobObject(
        job_handle,
        JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
        ctypes.byref(returned),
    ):
        raise _winerror("Could not query update Job Object liveness")
    return int(info.ActiveProcesses)


def _validate_launch(argv: Sequence[str], cwd: Path, nonce: str) -> tuple[list[str], str, str]:
    if not isinstance(argv, (list, tuple)) or not argv:
        raise ValueError("argv must be a non-empty list of strings")
    if any(not isinstance(arg, str) or "\0" in arg for arg in argv):
        raise ValueError("argv entries must be NUL-free strings")
    executable = Path(argv[0])
    if not executable.is_absolute():
        raise ValueError("argv[0] must be an absolute executable path")
    executable = executable.resolve(strict=True)
    if not executable.is_file():
        raise ValueError("argv[0] must identify a file")
    working_directory = Path(cwd)
    if not working_directory.is_absolute() or not working_directory.is_dir():
        raise ValueError("cwd must be an existing absolute directory")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", nonce):
        raise ValueError("nonce must be exactly 32 hexadecimal characters")
    normalized_argv = [str(executable), *argv[1:]]
    return normalized_argv, str(executable), str(working_directory.resolve(strict=True))


def _duplicate_recovery_pins(kernel32, handles: Sequence[int]) -> list[int]:
    """Duplicate only verifier-owned disk pins, never make originals inheritable."""
    if (not isinstance(handles, (list, tuple)) or not 1 <= len(handles) <= 4098
            or any(type(handle) is not int or handle <= 0 for handle in handles)
            or len(set(handles)) != len(handles)):
        raise ValueError("Recovery requires a bounded explicit list of unique file pins.")
    duplicates = []
    try:
        current = kernel32.GetCurrentProcess()
        for handle in handles:
            if kernel32.GetFileType(handle) != FILE_TYPE_DISK:
                raise UpdateProcessError("Recovery inheritance accepts disk file pins only.")
            duplicate = wintypes.HANDLE()
            if not kernel32.DuplicateHandle(current, handle, current, ctypes.byref(duplicate),
                                             0, True, DUPLICATE_SAME_ACCESS):
                raise _winerror("Could not duplicate a verified recovery file pin")
            duplicates.append(_handle_value(duplicate))
        return duplicates
    except BaseException:
        for handle in duplicates:
            kernel32.CloseHandle(handle)
        raise


def _launch_windows(argv: list[str], executable: str, cwd: str, nonce: str,
                    *, recovery_pin_handles: Sequence[int] | None = None):
    kernel32 = _kernel32()
    _set_prototypes(kernel32)
    job_name = f"Local\\Przerywnik.Update.{nonce.lower()}"
    ctypes.set_last_error(0)
    job = kernel32.CreateJobObjectW(None, job_name)
    job_value = _handle_value(job)
    if job_value is None or job_value == 0:
        raise _winerror("Could not create the update Job Object")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(job_value)
        raise UpdateProcessError("The nonce Job Object already exists.")

    process_info = _PROCESS_INFORMATION()
    attribute_list = None
    initialized = False
    duplicates = []
    recovery = recovery_pin_handles is not None
    try:
        if recovery:
            duplicates = _duplicate_recovery_pins(kernel32, recovery_pin_handles)
            # A Job's name disappears when its last open handle closes, even
            # while assigned processes survive. The old helper must retain
            # exactly one Job duplicate as well as its runtime pins, keeping
            # the atomic stable-name launch guard alive across controllers.
            current = kernel32.GetCurrentProcess()
            job_duplicate = wintypes.HANDLE()
            if not kernel32.DuplicateHandle(current, job_value, current,
                                             ctypes.byref(job_duplicate), 0, True, DUPLICATE_SAME_ACCESS):
                raise _winerror("Could not retain the recovery Job identity in its helper")
            duplicates.append(_handle_value(job_duplicate))
        limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # Explicit recovery is an independent operation. Its old helper/GUI must
        # survive controller close, errors and timeout, including COMMIT races.
        limits.BasicLimitInformation.LimitFlags = 0 if recovery else JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job_value,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            raise _winerror("Could not configure the update Job Object")

        attribute_size = ctypes.c_size_t(0)
        attribute_count = 2 if recovery else 1
        kernel32.InitializeProcThreadAttributeList(None, attribute_count, 0, ctypes.byref(attribute_size))
        if attribute_size.value == 0:
            raise _winerror("Could not size the process attribute list")
        attribute_list = ctypes.create_string_buffer(attribute_size.value)
        if not kernel32.InitializeProcThreadAttributeList(
            ctypes.cast(attribute_list, ctypes.c_void_p), attribute_count, 0, ctypes.byref(attribute_size)
        ):
            raise _winerror("Could not initialize the process attribute list")
        initialized = True
        job_handle_array = (wintypes.HANDLE * 1)(job_value)
        if not kernel32.UpdateProcThreadAttribute(
            ctypes.cast(attribute_list, ctypes.c_void_p),
            0,
            PROC_THREAD_ATTRIBUTE_JOB_LIST,
            ctypes.cast(job_handle_array, ctypes.c_void_p),
            ctypes.sizeof(job_handle_array),
            None,
            None,
        ):
            raise _winerror("Windows does not support atomic process-to-job assignment")
        if recovery:
            inherited_handles = (wintypes.HANDLE * len(duplicates))(*duplicates)
            if not kernel32.UpdateProcThreadAttribute(
                ctypes.cast(attribute_list, ctypes.c_void_p), 0,
                PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.cast(inherited_handles, ctypes.c_void_p), ctypes.sizeof(inherited_handles), None, None,
            ):
                raise _winerror("Windows could not bind the explicit recovery file pins")

        startup = _STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
        startup.lpAttributeList = ctypes.cast(attribute_list, ctypes.c_void_p).value
        command_line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        if not kernel32.CreateProcessW(
            executable,
            command_line,
            None,
            None,
            recovery,
            EXTENDED_STARTUPINFO_PRESENT,
            None,
            cwd,
            ctypes.cast(ctypes.pointer(startup), ctypes.c_void_p),
            ctypes.byref(process_info),
        ):
            raise _winerror("Windows could not create the update process in its Job Object")

        process_handle = _handle_value(process_info.hProcess)
        thread_handle = _handle_value(process_info.hThread)
        created_filetime = _creation_filetime(kernel32, process_handle)
        image_absolute = _process_image(kernel32, process_handle)
        if ntpath.normcase(image_absolute) != ntpath.normcase(executable):
            raise UpdateProcessError("The created process image does not match argv[0].")
        if not kernel32.CloseHandle(thread_handle):
            raise _winerror("Could not close the initial thread handle")
        process_info.hThread = None
        owned = OwnedProcess(job_value, process_handle, int(process_info.dwProcessId))
        process_info.hProcess = None
        return owned, ProcessIdentity(int(process_info.dwProcessId), created_filetime, image_absolute)
    except BaseException:
        if process_info.hThread:
            kernel32.CloseHandle(process_info.hThread)
        if process_info.hProcess:
            kernel32.CloseHandle(process_info.hProcess)
        # The ordinary adapter still contains failed launches. Recovery never
        # kills a created helper, even if a post-creation identity query fails.
        kernel32.CloseHandle(job_value)
        raise
    finally:
        if initialized and attribute_list is not None:
            kernel32.DeleteProcThreadAttributeList(ctypes.cast(attribute_list, ctypes.c_void_p))
        for handle in duplicates:
            kernel32.CloseHandle(handle)


class OwnedProcess:
    """A process and the unique Job Object that owns its full child tree."""

    def __init__(self, job_handle: int, process_handle: int, pid: int) -> None:
        self._job_handle = job_handle
        self._process_handle = process_handle
        self.pid = pid
        self._detached = False
        self._closed = False

    @classmethod
    def launch(cls, argv: Sequence[str], cwd: Path, nonce: str) -> OwnedProcess:
        normalized, executable, working_directory = _validate_launch(argv, Path(cwd), nonce)
        _win32_required()
        owned, _identity = _launch_windows(normalized, executable, working_directory, nonce)
        owned.identity = _identity
        return owned

    @classmethod
    def launch_recovery(cls, argv: Sequence[str], cwd: Path, nonce: str,
                        *, pinned_handles: Sequence[int]) -> OwnedProcess:
        """Explicit old-helper recovery with non-killing Job and exact pin inheritance.

        Originals stay caller-owned; parent copies of inheritable duplicates
        exist only around CreateProcess. HANDLE_LIST passes exactly those pins
        plus one own Job handle, retaining its stable name until helper exit.
        Existing R8 launch() remains non-inheriting and kill-on-close.
        """
        normalized, executable, working_directory = _validate_launch(argv, Path(cwd), nonce)
        _win32_required()
        owned, identity = _launch_windows(normalized, executable, working_directory, nonce,
                                          recovery_pin_handles=pinned_handles)
        owned.identity = identity
        return owned

    def wait(self, timeout_seconds: float) -> int | None:
        self._require_open()
        timeout = float(timeout_seconds)
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout_seconds must be finite and non-negative")
        milliseconds = min(0xFFFFFFFE, math.ceil(timeout * 1000))
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        status = int(kernel32.WaitForSingleObject(self._process_handle, milliseconds))
        if status == WAIT_TIMEOUT:
            return None
        if status != WAIT_OBJECT_0:
            raise _winerror("Could not wait for the owned process")
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(self._process_handle, ctypes.byref(code)):
            raise _winerror("Could not read the owned process exit code")
        return int(code.value)

    def running(self) -> bool:
        self._require_open()
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        status = int(kernel32.WaitForSingleObject(self._process_handle, 0))
        if status == WAIT_TIMEOUT:
            return True
        if status == WAIT_OBJECT_0:
            return False
        raise _winerror("Could not inspect the owned process state")

    def owns_identity(self, value: ProcessIdentity | Mapping[str, object]) -> bool:
        """Confirm a live process identity belongs to this exact job handle."""
        try:
            expected = ProcessIdentity.from_value(value)
            self._require_open()
            kernel32 = _kernel32()
            _set_prototypes(kernel32)
            process = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE,
                False,
                expected.pid,
            )
            process_handle = _handle_value(process)
            if process_handle is None or process_handle == 0:
                return False
            try:
                if _creation_filetime(kernel32, process_handle) != expected.created_filetime:
                    return False
                if ntpath.normcase(_process_image(kernel32, process_handle)) != ntpath.normcase(expected.image_absolute):
                    return False
                if int(kernel32.WaitForSingleObject(process_handle, 0)) != WAIT_TIMEOUT:
                    return False
                member = wintypes.BOOL()
                if not kernel32.IsProcessInJob(process_handle, self._job_handle, ctypes.byref(member)):
                    return False
                return bool(member.value)
            finally:
                kernel32.CloseHandle(process_handle)
        except (AttributeError, OSError, TypeError, ValueError, UpdateProcessError):
            return False

    def terminate_and_wait(self, timeout_seconds: float) -> bool:
        self._require_open()
        timeout = float(timeout_seconds)
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout_seconds must be finite and non-negative")
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        if not kernel32.TerminateJobObject(self._job_handle, 1):
            return False
        return self.wait_tree(timeout)

    def wait_tree(self, timeout_seconds: float) -> bool:
        """Wait for every process in this job without terminating any of them."""
        self._require_open()
        timeout = float(timeout_seconds)
        if not math.isfinite(timeout) or timeout < 0:
            raise ValueError("timeout_seconds must be finite and non-negative")
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        deadline = time.monotonic() + timeout
        while True:
            if _job_active_processes(kernel32, self._job_handle) == 0:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            kernel32.WaitForSingleObject(self._process_handle, min(100, max(1, math.ceil(remaining * 1000))))

    def detach_after_commit(self) -> None:
        self._require_open()
        if self._detached:
            return
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        limits = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # This adapter sets no other job limits; clearing kill-on-close lets
        # the committed application survive when the updater closes its job.
        limits.BasicLimitInformation.LimitFlags = 0
        if not kernel32.SetInformationJobObject(
            self._job_handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            raise _winerror("Could not detach the committed application from kill-on-close")
        self._detached = True

    def close(self) -> None:
        if self._closed:
            return
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        errors: list[UpdateProcessError] = []
        for attribute in ("_job_handle", "_process_handle"):
            handle = getattr(self, attribute)
            if handle:
                if kernel32.CloseHandle(handle):
                    setattr(self, attribute, None)
                else:
                    errors.append(_winerror(f"Could not close owned {attribute[1:-7]} handle"))
        self._closed = not errors
        if errors:
            raise errors[0]

    def _require_open(self) -> None:
        if self._closed or not self._process_handle or not self._job_handle:
            raise UpdateProcessError("The owned process handle is closed.")

    def __enter__(self) -> OwnedProcess:
        self._require_open()
        return self

    def __exit__(self, *_args) -> None:
        self.close()


class PinnedProcess:
    """Own one verified process handle until close; never reopen its PID to wait."""

    def __init__(self, identity: ProcessIdentity, process_handle: int, kernel32) -> None:
        self.identity = identity
        self._process_handle = process_handle
        self._kernel = kernel32

    def exited(self) -> bool:
        if self._process_handle is None:
            raise UpdateProcessError("The pinned process handle is closed.")
        status = int(self._kernel.WaitForSingleObject(self._process_handle, 0))
        if status == WAIT_OBJECT_0:
            return True
        if status == WAIT_TIMEOUT:
            return False
        raise _winerror("Could not determine whether the pinned process exited")

    def close(self) -> None:
        if self._process_handle is not None:
            if not self._kernel.CloseHandle(self._process_handle):
                raise _winerror("Could not close the pinned process handle")
            self._process_handle = None

    def __enter__(self) -> PinnedProcess:
        if self._process_handle is None:
            raise UpdateProcessError("The pinned process handle is closed.")
        return self

    def __exit__(self, *_args) -> None:
        self.close()


def pin_process(identity: ProcessIdentity | Mapping[str, object]) -> PinnedProcess:
    """Verify PID/creation/image now and retain an independently owned wait handle."""
    expected = ProcessIdentity.from_value(identity)
    kernel32 = _kernel32()
    _set_prototypes(kernel32)
    handle = _handle_value(kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, expected.pid))
    if not handle:
        raise _winerror("Could not pin the expected process")
    try:
        if _creation_filetime(kernel32, handle) != expected.created_filetime:
            raise UpdateProcessError("The PID belongs to a different process creation time.")
        if ntpath.normcase(_process_image(kernel32, handle)) != ntpath.normcase(ntpath.normpath(expected.image_absolute)):
            raise UpdateProcessError("The pinned process image does not match the expected process.")
        result = PinnedProcess(expected, handle, kernel32)
        result.exited()  # An ambiguous wait must fail before handing ownership to the caller.
        return result
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


def inspect_identity(identity: ProcessIdentity | Mapping[str, object]) -> str:
    """Observe live identity, definite exit/PID reuse, or an ambiguous unknown."""
    try:
        expected = ProcessIdentity.from_value(identity)
    except (TypeError, ValueError):
        return "unknown"
    if sys.platform != "win32":
        return "unknown"
    try:
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        process = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE,
            False,
            expected.pid,
        )
    except (AttributeError, OSError, UpdateProcessError):
        return "unknown"
    process_handle = _handle_value(process)
    if process_handle is None or process_handle == 0:
        # These fixed OpenProcess arguments are valid, and identity validation
        # excludes PID 0 and DWORD overflow. ERROR_INVALID_PARAMETER therefore
        # identifies a PID that no longer exists, not an access-denied process.
        return "exited" if ctypes.get_last_error() == ERROR_INVALID_PARAMETER else "unknown"
    try:
        created = _creation_filetime(kernel32, process_handle)
        if created <= 0:
            return "unknown"
        if created != expected.created_filetime:
            return "exited"  # Reused PID: the expected process has certainly exited.
        status = int(kernel32.WaitForSingleObject(process_handle, 0))
        try:
            actual_image = _process_image(kernel32, process_handle)
        except UpdateProcessError:
            # Some Windows versions no longer expose the image path after exit.
            # A matching creation FILETIME on this process object still rules
            # out PID reuse; a running process must pass both identity checks.
            return "exited" if status == WAIT_OBJECT_0 else "unknown"
        if ntpath.normcase(actual_image) != ntpath.normcase(ntpath.normpath(expected.image_absolute)):
            return "unknown"
        if status == WAIT_OBJECT_0:
            return "exited"
        if status == WAIT_TIMEOUT:
            return "running"
        return "unknown"
    except (OSError, ValueError, UpdateProcessError):
        return "unknown"
    finally:
        kernel32.CloseHandle(process_handle)


def current_identity() -> ProcessIdentity:
    """Return this process' stable identity from its own process handle."""
    kernel32 = _kernel32()
    _set_prototypes(kernel32)
    process_handle = _handle_value(kernel32.GetCurrentProcess())
    if process_handle is None or process_handle == 0:
        raise _winerror("Could not obtain the current process handle")
    pid = int(kernel32.GetCurrentProcessId())
    created_filetime = _creation_filetime(kernel32, process_handle)
    image_absolute = _process_image(kernel32, process_handle)
    if pid <= 0 or created_filetime <= 0:
        raise UpdateProcessError("Windows returned an invalid current process identity.")
    return ProcessIdentity(pid, created_filetime, image_absolute)


def is_current_process_in_job(nonce: str) -> bool:
    """Return whether this process belongs to the named update Job Object.

    Missing jobs, invalid nonces, unavailable APIs, and access failures all
    fail closed. The caller's current-process pseudo-handle is borrowed; only
    the opened Job Object handle is closed here.
    """
    if sys.platform != "win32" or not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", nonce):
        return False
    try:
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        job = kernel32.OpenJobObjectW(JOB_OBJECT_QUERY, False, f"Local\\Przerywnik.Update.{nonce.lower()}")
        job_handle = _handle_value(job)
        if job_handle is None or job_handle == 0:
            return False
        try:
            is_member = wintypes.BOOL()
            if not kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), job_handle, ctypes.byref(is_member)):
                return False
            return bool(is_member.value)
        finally:
            kernel32.CloseHandle(job_handle)
    except (AttributeError, OSError, UpdateProcessError, TypeError, ValueError):
        return False


def inspect_job(nonce: str) -> str:
    """Inspect the named update job; only a missing or empty job is exited."""
    if sys.platform != "win32" or not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", nonce):
        return "unknown"
    try:
        kernel32 = _kernel32()
        _set_prototypes(kernel32)
        ctypes.set_last_error(0)
        job = kernel32.OpenJobObjectW(JOB_OBJECT_QUERY, False, f"Local\\Przerywnik.Update.{nonce.lower()}")
        job_handle = _handle_value(job)
        if job_handle is None or job_handle == 0:
            return "exited" if ctypes.get_last_error() == ERROR_FILE_NOT_FOUND else "unknown"
        try:
            return "exited" if _job_active_processes(kernel32, job_handle) == 0 else "running"
        except (OSError, UpdateProcessError, ValueError):
            return "unknown"
        finally:
            kernel32.CloseHandle(job_handle)
    except (AttributeError, OSError, UpdateProcessError, TypeError, ValueError):
        return "unknown"


def current_parent_identity() -> ProcessIdentity | None:
    """Read this process' real Windows parent identity from an OS snapshot."""
    if sys.platform != "win32":
        return None
    kernel32 = _kernel32()
    _set_prototypes(kernel32)
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    snapshot_handle = _handle_value(snapshot)
    invalid_handle = ctypes.c_void_p(-1).value
    if snapshot_handle is None or snapshot_handle == 0 or snapshot_handle == invalid_handle:
        return None
    parent_pid = None
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel32.Process32FirstW(snapshot_handle, ctypes.byref(entry)):
            return None
        current_pid = int(kernel32.GetCurrentProcessId())
        while True:
            if int(entry.th32ProcessID) == current_pid:
                parent_pid = int(entry.th32ParentProcessID)
                break
            if not kernel32.Process32NextW(snapshot_handle, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot_handle)
    if not parent_pid or parent_pid == int(kernel32.GetCurrentProcessId()):
        return None
    parent = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, parent_pid)
    parent_handle = _handle_value(parent)
    if parent_handle is None or parent_handle == 0:
        return None
    try:
        if int(kernel32.WaitForSingleObject(parent_handle, 0)) != WAIT_TIMEOUT:
            return None
        created_filetime = _creation_filetime(kernel32, parent_handle)
        image_absolute = _process_image(kernel32, parent_handle)
        if created_filetime <= 0 or not ntpath.isabs(image_absolute):
            return None
        return ProcessIdentity(parent_pid, created_filetime, image_absolute)
    except (OSError, UpdateProcessError, ValueError):
        return None
    finally:
        kernel32.CloseHandle(parent_handle)
