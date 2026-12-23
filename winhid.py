"""Minimal Windows HID access (setupapi / hid.dll / kernel32) using only ctypes."""

import ctypes
import hashlib
from ctypes import wintypes as w

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
hid = ctypes.WinDLL("hid", use_last_error=True)

GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE = ctypes.c_void_p(-1).value
DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x02, 0x10
HIDP_STATUS_SUCCESS = 0x00110000
WAIT_OBJECT_0, WAIT_TIMEOUT = 0, 0x102
ERROR_ACCESS_DENIED, ERROR_ALREADY_EXISTS = 5, 183
ERROR_OPERATION_ABORTED, ERROR_IO_PENDING = 995, 997


class GUID(ctypes.Structure):
    _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]


class InterfaceData(ctypes.Structure):  # SP_DEVICE_INTERFACE_DATA
    _fields_ = [("cbSize", w.DWORD), ("guid", GUID), ("flags", w.DWORD), ("reserved", ctypes.c_size_t)]


class Attributes(ctypes.Structure):  # HIDD_ATTRIBUTES
    _fields_ = [("size", w.ULONG), ("vid", w.USHORT), ("pid", w.USHORT), ("version", w.USHORT)]


class Caps(ctypes.Structure):  # HIDP_CAPS
    _fields_ = [("usage", w.USHORT), ("usage_page", w.USHORT), ("input_len", w.USHORT),
                ("output_len", w.USHORT), ("feature_len", w.USHORT), ("rest", w.USHORT * 27)]


class Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                ("offset", w.DWORD), ("offset_high", w.DWORD), ("event", w.HANDLE)]


def _proto(dll, name, restype, *argtypes):
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = restype, argtypes
    return fn


P = ctypes.POINTER
CreateFile = _proto(kernel32, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID,
                    w.DWORD, w.DWORD, w.HANDLE)
CloseHandle = _proto(kernel32, "CloseHandle", w.BOOL, w.HANDLE)
CreateMutex = _proto(kernel32, "CreateMutexW", w.HANDLE, w.LPVOID, w.BOOL, w.LPCWSTR)
CreateEvent = _proto(kernel32, "CreateEventW", w.HANDLE, w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR)
ReadFile = _proto(kernel32, "ReadFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, P(w.DWORD), P(Overlapped))
WriteFile = _proto(kernel32, "WriteFile", w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, P(w.DWORD), P(Overlapped))
WaitForSingleObject = _proto(kernel32, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
CancelIoEx = _proto(kernel32, "CancelIoEx", w.BOOL, w.HANDLE, P(Overlapped))
GetOverlappedResult = _proto(kernel32, "GetOverlappedResult", w.BOOL, w.HANDLE, P(Overlapped),
                             P(w.DWORD), w.BOOL)
GetClassDevs = _proto(setupapi, "SetupDiGetClassDevsW", w.HANDLE, P(GUID), w.LPCWSTR, w.HWND, w.DWORD)
EnumInterfaces = _proto(setupapi, "SetupDiEnumDeviceInterfaces", w.BOOL, w.HANDLE, w.LPVOID, P(GUID),
                        w.DWORD, P(InterfaceData))
GetInterfaceDetail = _proto(setupapi, "SetupDiGetDeviceInterfaceDetailW", w.BOOL, w.HANDLE,
                            P(InterfaceData), w.LPVOID, w.DWORD, P(w.DWORD), w.LPVOID)
DestroyList = _proto(setupapi, "SetupDiDestroyDeviceInfoList", w.BOOL, w.HANDLE)
GetHidGuid = _proto(hid, "HidD_GetHidGuid", None, P(GUID))
GetAttributes = _proto(hid, "HidD_GetAttributes", ctypes.c_ubyte, w.HANDLE, P(Attributes))
GetPreparsedData = _proto(hid, "HidD_GetPreparsedData", ctypes.c_ubyte, w.HANDLE, P(w.LPVOID))
FreePreparsedData = _proto(hid, "HidD_FreePreparsedData", ctypes.c_ubyte, w.LPVOID)
GetCaps = _proto(hid, "HidP_GetCaps", ctypes.c_long, w.LPVOID, P(Caps))


def _error():
    return ctypes.WinError(ctypes.get_last_error())


def _interface_paths():
    guid = GUID()
    GetHidGuid(ctypes.byref(guid))
    devs = GetClassDevs(ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if devs == INVALID_HANDLE:
        raise _error()
    try:
        data = InterfaceData(cbSize=ctypes.sizeof(InterfaceData))
        i = 0
        while EnumInterfaces(devs, None, ctypes.byref(guid), i, ctypes.byref(data)):
            i += 1
            need = w.DWORD()
            GetInterfaceDetail(devs, ctypes.byref(data), None, 0, ctypes.byref(need), None)
            buf = ctypes.create_string_buffer(max(need.value, 8))
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W: DWORD cbSize (8 on x64, 6 on x86), then the path
            w.DWORD.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if GetInterfaceDetail(devs, ctypes.byref(data), buf, len(buf), None, None):
                yield ctypes.wstring_at(ctypes.addressof(buf) + 4)
    finally:
        DestroyList(devs)


def enumerate_hid():
    """Return [(path, vid, pid, usage_page, input_len, output_len)] for present HID collections.

    Report lengths include the report ID byte. Devices are opened without read/write
    access, so nothing is sent to them.
    """
    found = []
    for path in _interface_paths():
        handle = CreateFile(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
        if handle == INVALID_HANDLE:
            continue
        try:
            attrs, caps, prep = Attributes(size=ctypes.sizeof(Attributes)), Caps(), w.LPVOID()
            if not GetAttributes(handle, ctypes.byref(attrs)) or \
                    not GetPreparsedData(handle, ctypes.byref(prep)):
                continue
            try:
                ok = GetCaps(prep, ctypes.byref(caps)) == HIDP_STATUS_SUCCESS
            finally:
                FreePreparsedData(prep)
            if ok:
                found.append((path, attrs.vid, attrs.pid, caps.usage_page, caps.input_len, caps.output_len))
        finally:
            CloseHandle(handle)
    return sorted(found)


class AlreadyOpen(Exception):
    pass


class Device:
    """One open HID device. Reports are exchanged with their leading report ID byte."""

    def __init__(self, path):
        self.handle = self.event = self.mutex = None
        self.pending = None  # (OVERLAPPED, buffer) that Windows may still be writing to
        # Named mutex: keeps a second bqpsu off the device. Windows drops it if we crash.
        name = "Global\\bqpsu-" + hashlib.sha256(path.lower().encode()).hexdigest()[:32]
        self.mutex = CreateMutex(None, False, name)
        err = ctypes.get_last_error()
        if err == ERROR_ALREADY_EXISTS or (not self.mutex and err == ERROR_ACCESS_DENIED):
            self.close()
            raise AlreadyOpen(path)
        if not self.mutex:
            raise ctypes.WinError(err)
        handle = CreateFile(path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                            None, OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        if handle == INVALID_HANDLE:
            exc = _error()
            self.close()
            raise exc
        self.handle = handle
        self.event = CreateEvent(None, True, False, None)
        if not self.event:
            exc = _error()
            self.close()
            raise exc

    def _finish(self):
        """Cancel the pending transfer unless it is done, and wait until Windows is finished with it.

        Returns (ok, bytes moved, error). self.pending is cleared only at the end, so if Ctrl-C
        interrupts this, the memory stays referenced and the next call finishes the job.
        """
        ov, _ = self.pending
        count = w.DWORD()
        CancelIoEx(self.handle, ctypes.byref(ov))  # does nothing if already completed
        ok = GetOverlappedResult(self.handle, ctypes.byref(ov), ctypes.byref(count), True)
        err = ctypes.get_last_error()
        self.pending = None
        return ok, count.value, err

    def _transfer(self, fn, buf, timeout):
        """Run an overlapped ReadFile/WriteFile. Returns bytes moved, or None on timeout."""
        if self.pending:  # left over from an interrupted transfer
            self._finish()
        ov = Overlapped(event=self.event)
        self.pending = ov, buf  # before the call: Ctrl-C can hit right after it
        if not fn(self.handle, buf, len(buf), None, ctypes.byref(ov)):
            err = ctypes.get_last_error()
            if err != ERROR_IO_PENDING:
                self.pending = None
                raise ctypes.WinError(err)
        WaitForSingleObject(self.event, max(0, int(timeout * 1000 + 0.999)))
        ok, count, err = self._finish()
        if ok:
            return count
        if err == ERROR_OPERATION_ABORTED:
            return None
        raise ctypes.WinError(err)

    def read(self, size, timeout):
        """Return one input report, or None on timeout."""
        buf = ctypes.create_string_buffer(size)
        n = self._transfer(ReadFile, buf, timeout)
        return None if n is None else buf.raw[:n]

    def write(self, data, timeout):
        """Send one output report. Returns False on timeout."""
        buf = ctypes.create_string_buffer(bytes(data), len(data))
        return self._transfer(WriteFile, buf, timeout) is not None

    def close(self):
        if self.pending:
            self._finish()
        for name in ("handle", "event", "mutex"):
            if getattr(self, name):
                CloseHandle(getattr(self, name))
                setattr(self, name, None)
