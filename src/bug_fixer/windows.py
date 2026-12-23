"""A job of Windows: a group of processes that ends all together, whatever each of them has started.

taskkill walks the tree of processes, and one that starts at that moment can escape.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

KILL_ON_CLOSE = 0x2000
JOB_MEMORY = 0x200
EXTENDED_LIMITS = 9


class _Basic(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _Extended(ctypes.Structure):
    _fields_ = [
        ("Basic", _Basic),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class Job:
    def __init__(self, process_handle: int, memory: int):
        self._api = ctypes.WinDLL("kernel32", use_last_error=True)
        self._api.CreateJobObjectW.restype = wintypes.HANDLE
        self._api.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self._api.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        self._api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self._api.CloseHandle.argtypes = [wintypes.HANDLE]
        limits = _Extended()
        limits.Basic.LimitFlags = KILL_ON_CLOSE | JOB_MEMORY
        limits.JobMemoryLimit = memory
        self._handle = self._api.CreateJobObjectW(None, None)
        size = ctypes.sizeof(limits)
        if (
            not self._handle
            or not self._api.SetInformationJobObject(self._handle, EXTENDED_LIMITS, ctypes.byref(limits), size)
            or not self._api.AssignProcessToJobObject(self._handle, process_handle)
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        """Closing it ends every process that is still inside."""
        self._api.CloseHandle(self._handle)
