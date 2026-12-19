"""Windows controller buttons via Raw Input. Keyboard polling reads only assigned
shortcuts; callers choose the foreground policy for radio and speech separately."""
import ctypes as c
from ctypes import wintypes as w
import hashlib
from time import perf_counter
from pathlib import Path
import time

from tire_reader.window_visibility import GAME_PROCESSES


# Raw Input can keep arriving while a game is running. A poll must return to
# the shared HTTP/WebSocket loop even when the native queue never becomes empty.
POLL_MESSAGES = 64
POLL_REPORTS = 64
POLL_SECONDS = .004


class Registration(c.Structure):
    _fields_ = [('page', w.USHORT), ('usage', w.USHORT), ('flags', w.DWORD), ('window', w.HWND)]


class Header(c.Structure):
    _fields_ = [('kind', w.DWORD), ('size', w.DWORD), ('device', w.HANDLE), ('param', w.WPARAM)]


def function(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


def modifier_mask(key_state):
    return sum(bit for bit, keys in ((1, (0x11,)), (2, (0x12,)), (4, (0x10,)), (8, (0x5b, 0x5c)))
               if any(key_state(vk) & 0x8000 for vk in keys))


class WindowsButtons:
    usages = ((1, 4), (1, 5), (1, 8), (2, 2))

    def __init__(self):
        user = c.WinDLL('user32', use_last_error=True)
        kernel = c.WinDLL('kernel32', use_last_error=True)
        hid = c.WinDLL('hid', use_last_error=True)
        # At 1 kHz a single GIL reacquisition behind a CPU-bound thread can
        # cost several reports. Only retain it for short, non-waiting reads
        # and in-memory HID decoding. Never hold it over message dispatch,
        # device discovery, window/process operations or the idle wait.
        # Win64 has one calling convention. Win32 still needs stdcall.
        quick_user, quick_kernel, quick_hid = user, kernel, hid
        if c.sizeof(c.c_void_p) == 8:
            quick_user, quick_kernel, quick_hid = (
                c.PyDLL(lib, use_last_error=True) for lib in ('user32', 'kernel32', 'hid'))
        pointer = c.POINTER
        self.wait_messages = function(user, 'MsgWaitForMultipleObjectsEx', w.DWORD,
                                      w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.DWORD)
        create_event = function(kernel, 'CreateEventW', w.HANDLE, w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR)
        self.signal = function(kernel, 'SetEvent', w.BOOL, w.HANDLE)
        self.tick_count = function(quick_kernel, 'GetTickCount', w.DWORD)
        self.info = function(user, 'GetRawInputDeviceInfoW', w.UINT, w.HANDLE, w.UINT, w.LPVOID, pointer(w.UINT))
        self.raw = function(quick_user, 'GetRawInputData', w.UINT, w.HANDLE, w.UINT, w.LPVOID, pointer(w.UINT), w.UINT)
        self.register = function(user, 'RegisterRawInputDevices', w.BOOL, pointer(Registration), w.UINT, w.UINT)
        self.peek = function(user, 'PeekMessageW', w.BOOL, pointer(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
        self.dispatch = function(user, 'DispatchMessageW', c.c_ssize_t, pointer(w.MSG))
        self.destroy = function(user, 'DestroyWindow', w.BOOL, w.HWND)
        self.keys = function(quick_user, 'GetAsyncKeyState', w.SHORT, c.c_int)
        self.foreground = function(user, 'GetForegroundWindow', w.HWND)
        self.window_pid = function(user, 'GetWindowThreadProcessId', w.DWORD, w.HWND, pointer(w.DWORD))
        self.open_process = function(kernel, 'OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        self.process_name = function(kernel, 'QueryFullProcessImageNameW', w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, pointer(w.DWORD))
        self.close_handle = function(kernel, 'CloseHandle', w.BOOL, w.HANDLE)
        self.get_caps = function(hid, 'HidP_GetCaps', w.LONG, w.LPVOID, w.LPVOID)
        self.get_usages = function(quick_hid, 'HidP_GetUsages', w.LONG, c.c_int, w.USHORT, w.USHORT,
                                   pointer(w.USHORT), pointer(w.ULONG), w.LPVOID, w.LPVOID, w.ULONG)
        self.get_hat = function(quick_hid, 'HidP_GetUsageValue', w.LONG, c.c_int, w.USHORT, w.USHORT, w.USHORT,
                                pointer(w.ULONG), w.LPVOID, w.LPVOID, w.ULONG)
        self.get_value_caps = function(hid, 'HidP_GetSpecificValueCaps', w.LONG, c.c_int, w.USHORT, w.USHORT,
                                       w.USHORT, w.LPVOID, pointer(w.USHORT), w.LPVOID)
        create = function(user, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                          c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
        self.window = create(0, 'STATIC', None, 0, 0, 0, 0, 0, w.HWND(-3), None, None, None)
        if not self.window:
            raise c.WinError(c.get_last_error())
        regs = (Registration * len(self.usages))(*(Registration(p, u, 0x2100, self.window) for p, u in self.usages))
        if not self.register(regs, len(regs), c.sizeof(Registration)):
            error = c.WinError(c.get_last_error())
            if not self.destroy(self.window):
                error.unclosed_input = self
            raise error
        self.control = create_event(None, False, False, None)
        if not self.control:
            error = c.WinError(c.get_last_error())
            self.close()
            raise error
        self.wait_handles = (w.HANDLE * 1)(self.control)
        self.devices = {}
        self._pending_reports = None
        self.backlogged = False
        self.held_shortcuts = {}
        self.last_pid = None
        self.game = None

    def close(self):
        self._pending_reports = None
        regs = (Registration * len(self.usages))(*(Registration(p, u, 1, None) for p, u in self.usages))
        unregistered = self.register(regs, len(regs), c.sizeof(Registration))
        destroyed = self.destroy(self.window)
        closed = not self.control or self.close_handle(self.control)
        if not (unregistered and destroyed and closed):
            error = OSError('입력 장치 연결 정리를 확인할 수 없습니다.')
            error.unclosed_input = self
            raise error

    def foreground_game(self):
        pid = w.DWORD()
        self.window_pid(self.foreground(), c.byref(pid))
        if pid.value != self.last_pid:
            self.last_pid, self.game = pid.value, None
            process = self.open_process(0x1000, False, pid.value)
            if process:
                try:
                    size = w.DWORD(32768)
                    name = c.create_unicode_buffer(size.value)
                    if self.process_name(process, 0, name, c.byref(size)):
                        exe = Path(name.value).name.lower()
                        if exe in GAME_PROCESSES:
                            self.game = 'iracing'
                        elif exe == 'le mans ultimate.exe':
                            self.game = 'lmu'
                finally:
                    self.close_handle(process)
        return self.game

    def descriptor(self, device):
        size = w.UINT()
        if self.info(device, 0x20000005, None, c.byref(size)) != 0 or not size.value:
            return None
        descriptor = c.create_string_buffer(size.value)
        if self.info(device, 0x20000005, descriptor, c.byref(size)) == 0xffffffff:
            return None
        if self.info(device, 0x20000007, None, c.byref(size)) != 0:
            return None
        name = c.create_unicode_buffer(size.value + 1)
        if self.info(device, 0x20000007, name, c.byref(size)) == 0xffffffff:
            return None
        identity = hashlib.sha256(name.value.lower().encode()).hexdigest()[:24]
        # HIDP_CAPS contains 32 USHORTs. NumberInputDataIndices sizes the usage list.
        caps = (w.USHORT * 32)()
        if self.get_caps(descriptor, caps) < 0:
            return None
        # HIDP_VALUE_CAPS.LogicalMin/Max at offsets 40/44. Hats can start at 0 or 1.
        hat_caps = c.create_string_buffer(72)
        count = w.USHORT(1)
        hat = None
        if self.get_value_caps(0, 1, 0, 0x39, hat_caps, c.byref(count), descriptor) >= 0:
            hat = (c.c_int32.from_buffer(hat_caps, 40).value, c.c_int32.from_buffer(hat_caps, 44).value)
        return descriptor, identity, max(1, caps[25]), hat

    def report(self, device, report):
        if device not in self.devices:
            self.devices[device] = self.descriptor(device)
        entry = self.devices[device]
        if entry is None:
            return []
        descriptor, identity, maximum, hat = entry
        watched = getattr(self, 'watched', None)
        if watched is not None and identity not in watched:
            return []
        prefix = f'hid:{identity}:'
        changes = []
        usages = (w.USHORT * maximum)()
        count = w.ULONG(maximum)
        if self.get_usages(0, 9, 0, usages, c.byref(count), descriptor, report, len(report)) >= 0:
            changes.append((prefix + f'buttons:{report[0]}', {prefix + f'b{n}' for n in usages[:count.value]}))
        if hat and (watched is None or identity in self.hats):
            value = w.ULONG()
            if self.get_hat(0, 1, 0, 0x39, c.byref(value), descriptor, report, len(report)) >= 0:
                active = set()
                if hat[0] <= value.value <= hat[1]:
                    active.add(prefix + f'h{value.value - hat[0]}')
                changes.append((prefix + 'hat', active))
        return changes

    def _packet(self, handle):
        # A DWORD-aligned scratch buffer serves normal wheel reports in one call.
        # Never retain a pointer into this storage across a dispatch.
        data = getattr(self, '_buffer', None)
        if data is None:
            self._buffer = data = (w.DWORD * 1024)()
        header_size = c.sizeof(Header)
        size = w.UINT(c.sizeof(data))
        used = self.raw(handle, 0x10000003, data, c.byref(size), header_size)
        if used == 0xffffffff:
            size = w.UINT()
            if (self.raw(handle, 0x10000003, None, c.byref(size), header_size) != 0
                    or not c.sizeof(data) < size.value <= 16 * 1024 * 1024):
                return None
            data = (w.DWORD * ((size.value+3)//4))()
            if size.value <= 65536:
                self._buffer = data
            used = self.raw(handle, 0x10000003, data, c.byref(size), header_size)
        if not header_size + 8 <= used <= c.sizeof(data):
            return None
        header = Header.from_buffer(data)
        stride, count = (w.DWORD * 2).from_buffer(data, header_size)
        if (header.kind != 2 or not stride or not count or header.size > used
                or stride * count > header.size - header_size - 8):
            return None
        # Unknown devices still reach report() for descriptor discovery.
        # InputState includes previously held controls until their release.
        watched = getattr(self, 'watched', None)
        if watched is not None:
            entry = self.devices.get(header.device)
            if entry and entry[1] not in watched:
                return None
        payload = c.string_at(c.addressof(data) + header_size + 8, stride * count)
        return header.device, payload, stride, 0

    def message_age(self, stamp):
        # MSG.time and GetTickCount share the 32-bit millisecond clock.
        if stamp is None or not hasattr(self, 'tick_count'):
            return None
        age = (self.tick_count() - stamp) & 0xffffffff
        return age if age < 0x80000000 else None

    def wake(self):
        # Called under the reader lock, never after the owner closes the handle.
        if not self.signal(self.control):
            raise c.WinError(c.get_last_error())

    def wait_for_input(self):
        # Wake immediately for queued WM_INPUT, including previously seen data.
        # The timeout also bounds idle keyboard polling and shutdown latency.
        result = self.wait_messages(1, self.wait_handles, 16, 0x0400, 0x0004)
        if result == 0xffffffff:
            raise c.WinError(c.get_last_error())

    def changes(self):
        changes = []
        self.change_times = []
        self.read_times = []
        # An exhausted slice must resume after yielding to ASGI, rather than
        # adding the idle poll delay while old wheel reports are still queued.
        self.backlogged = True
        message = w.MSG()
        deadline = time.monotonic() + POLL_SECONDS
        messages = reports = 0
        while time.monotonic() < deadline:
            pending = getattr(self, '_pending_reports', None)
            if pending is not None:
                if reports >= POLL_REPORTS:
                    break
                device, payload, stride, offset = pending
                decoded = self.report(device, payload[offset:offset + stride])
                changes.extend(decoded)
                self.change_times.extend([self._packet_time] * len(decoded))
                self.read_times.extend([self._read_time] * len(decoded))
                reports += 1
                offset += stride
                self._pending_reports = ((device, payload, stride, offset)
                                         if offset < len(payload) else None)
                continue
            if messages >= POLL_MESSAGES:
                break
            if not self.peek(c.byref(message), self.window, 0, 0, 1):
                self.backlogged = False
                break
            messages += 1
            if message.message == 0xfe and message.wParam in (1, 2):
                # Arrival can reuse a handle or follow an early descriptor miss.
                entry = self.devices.pop(message.lParam, None)
                if entry:
                    changes.append(('removed', 'hid:' + entry[1] + ':'))
                    self.change_times.append(None)
                    self.read_times.append(None)
            elif message.message == 0xff:
                self._packet_time = message.time
                self._read_time = perf_counter()
                try:
                    self._pending_reports = self._packet(message.lParam)
                finally:
                    self.dispatch(c.byref(message))
                continue
            self.dispatch(c.byref(message))
        self.slice_messages, self.slice_reports = messages, reports
        return changes

    def shortcuts_down(self, bindings):
        if not bindings:
            self.held_shortcuts.clear()
            return set()
        down = {vk for vk in {vk for _, vk, _ in bindings} if self.keys(vk) & 0x8000}
        mods = modifier_mask(self.keys) if down - self.held_shortcuts.keys() else 0
        self.held_shortcuts = {vk: self.held_shortcuts.get(vk, mods) for vk in down}
        return {key for key, vk, mask in bindings if self.held_shortcuts.get(vk) == mask}
