"""Live hook test: python tests/live_hotkey_priority.py

Not part of the automatic suite: it takes keyboard focus for a few seconds, so do not type meanwhile.
Real Windows hooks and key events, but a stand-in window manager and Alt+F22, which nothing uses.
"""
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hotkey_priority as hp

u = hp.user32
F22, ALT, SHIFT = 0x85, 0xA4, 0xA0
WNDPROC = ctypes.WINFUNCTYPE(hp.LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
hp._declare(u, 'DefWindowProcW', hp.LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
hp._declare(u, 'CreateWindowExW', wintypes.HWND, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            *[ctypes.c_int] * 4, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
hp._declare(u, 'SetForegroundWindow', wintypes.BOOL, wintypes.HWND)
hp._declare(u, 'DestroyWindow', wintypes.BOOL, wintypes.HWND)
hp._declare(u, 'PostThreadMessageW', wintypes.BOOL, wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT), ('proc', WNDPROC), ('a', ctypes.c_int), ('b', ctypes.c_int),
                ('instance', wintypes.HINSTANCE), ('icon', wintypes.HANDLE), ('cursor', wintypes.HANDLE),
                ('brush', wintypes.HANDLE), ('menu', wintypes.LPCWSTR), ('name', wintypes.LPCWSTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('vk', wintypes.WORD), ('scan', wintypes.WORD), ('flags', wintypes.DWORD), ('time', wintypes.DWORD),
                ('extra', ctypes.c_size_t)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('ki', KEYBDINPUT), ('pad', ctypes.c_ubyte * 8)]


def pump(seconds):
    end, message = time.monotonic() + seconds, wintypes.MSG()
    while time.monotonic() < end:
        while u.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            u.DispatchMessageW(ctypes.byref(message))
        time.sleep(.002)


def key(vk, up=False):
    event = INPUT(1, KEYBDINPUT(vk, 0, 2 if up else 0, 0, 0))
    assert u.SendInput(1, ctypes.byref(event), ctypes.sizeof(INPUT)) == 1
    pump(.03)


class FakeWindowManager:
    """Swallows Alt+F22 and counts it, exactly as GlazeWM treats a bound shortcut."""
    def __init__(self):
        self.seen, started = 0, threading.Event()
        self.thread = threading.Thread(target=self.run, args=(started,), daemon=True)
        self.thread.start(); started.wait()

    def run(self, started):
        @hp.HOOKPROC
        def hook(code, message, data):
            vk = ctypes.cast(data, ctypes.POINTER(hp.KBDLLHOOKSTRUCT)).contents.vkCode
            if code == 0 and vk == F22 and message in hp.KEY_DOWN and 'alt' in hp.held_modifiers():
                self.seen += 1
                return 1
            return u.CallNextHookEx(None, code, message, data)
        handle = u.SetWindowsHookExW(hp.WH_KEYBOARD_LL, hook, hp.kernel32.GetModuleHandleW(None), 0)
        message = wintypes.MSG()
        u.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
        started.set()
        while u.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(message))
        u.UnhookWindowsHookEx(handle)

    def close(self):
        u.PostThreadMessageW(self.thread.native_id, 0x12, 0, 0)
        self.thread.join(2)


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.received = {}
        self.proc = WNDPROC(self.on_message)
        self.name = f'GlazePriorityTest{id(self)}'
        instance = hp.kernel32.GetModuleHandleW(None)
        u.RegisterClassW(ctypes.byref(WNDCLASS(0, self.proc, 0, 0, instance, None, None, None, None, self.name)))
        self.previous = u.GetForegroundWindow()
        self.panel, self.other = (u.CreateWindowExW(0x88, self.name, n, 0x90000000, 40, y, 160, 40, None, None, instance, None)
                                  for n, y in (('panel', 40), ('other', 90)))
        self.wm = FakeWindowManager()
        self.addCleanup(self.tidy)
        self.stop = hp.kernel32.CreateEventW(None, True, False, None)
        self.thread = None

    def tidy(self):
        self.turn_off()
        self.wm.close()
        for vk in (F22, SHIFT, ALT):
            key(vk, up=True)
        u.DestroyWindow(self.panel); u.DestroyWindow(self.other)
        u.SetForegroundWindow(self.previous)

    def on_message(self, hwnd, message, wp, lp):
        if message in hp.KEY_DOWN and wp == F22:
            self.received[hwnd] = self.received.get(hwnd, 0) + 1
        return 0 if message == 0x112 else u.DefWindowProcW(hwnd, message, wp, lp)

    def turn_on(self):
        ready = threading.Event()
        self.listener = hp.Listener(0, load=lambda: (frozenset({'alt'}), frozenset({F22}), True),
                                    panel_active=lambda: u.GetForegroundWindow() == self.panel)
        self.thread = threading.Thread(target=self.listener.run, args=([self.stop], ready.set), daemon=True)
        self.thread.start()
        self.assertTrue(ready.wait(3))

    def turn_off(self):
        if self.thread:
            hp.kernel32.SetEvent(self.stop)
            self.thread.join(2)
            self.assertFalse(self.thread.is_alive())
            self.thread = None

    def focus(self, hwnd):
        key(ALT); u.SetForegroundWindow(hwnd); key(ALT, up=True)  # Windows only lets the input owner change focus
        pump(.05)
        self.assertEqual(u.GetForegroundWindow(), hwnd, 'could not take focus; is someone typing?')

    def press(self, *modifiers):
        """(times the window manager saw it, times the focused window received it)"""
        self.wm.seen, self.received = 0, {}
        for vk in (*modifiers, F22): key(vk)
        for vk in (F22, *reversed(modifiers)): key(vk, up=True)
        return self.wm.seen, self.received.get(u.GetForegroundWindow(), 0)

    def test_routing_follows_focus(self):
        self.focus(self.panel)
        self.assertEqual(self.press(ALT), (1, 0), 'baseline without the feature')
        self.turn_on()
        self.assertEqual(self.press(ALT), (0, 1))
        self.assertEqual(self.press(ALT, SHIFT)[0], 1, 'other modifiers are left alone')
        self.focus(self.other)
        self.assertEqual(self.press(ALT), (1, 0))
        self.assertIsNone(self.listener.hook)
        self.focus(self.panel)
        self.assertEqual(self.press(ALT), (0, 1))
        self.turn_off()
        self.assertEqual(self.press(ALT), (1, 0), 'original behavior returns immediately')

    def test_survives_window_manager_restart(self):
        self.turn_on()
        self.focus(self.panel)
        self.focus(self.other)
        self.wm.close(); self.wm = FakeWindowManager()  # its hook is now newer than any of ours
        self.focus(self.panel)
        self.assertEqual(self.press(ALT), (0, 1))

    def test_held_key_after_panel_closes(self):
        self.turn_on()
        self.focus(self.panel)
        self.wm.seen, self.received = 0, {}
        key(ALT); key(F22)
        u.SetForegroundWindow(self.other); pump(.05)
        self.assertEqual(u.GetForegroundWindow(), self.other)
        for _ in range(10): key(F22)
        self.assertEqual((self.wm.seen, self.received), (0, {self.panel: 1}))
        key(F22, up=True); key(ALT, up=True)
        self.assertIsNone(self.listener.hook)
        self.assertEqual(self.press(ALT), (1, 0))

    def test_rapid_open_and_close(self):
        self.turn_on()
        for _ in range(30):
            self.focus(self.panel); self.assertEqual(self.press(ALT), (0, 1))
            self.focus(self.other); self.assertEqual(self.press(ALT), (1, 0))
        self.assertFalse(any(u.GetAsyncKeyState(vk) & 0x8000 for vk in (ALT, SHIFT, F22)), 'stuck key')


    def test_ends_when_flow_exits(self):
        flow = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(.5)'], creationflags=0x08000000)
        handle = hp.kernel32.OpenProcess(hp.SYNCHRONIZE, False, flow.pid)
        listener = hp.Listener(flow.pid, load=lambda: (frozenset({'alt'}), frozenset({F22}), True), panel_active=lambda: True)
        self.assertEqual(listener.run([handle, self.stop]), 0)
        self.assertIsNone(listener.hook)


if __name__ == '__main__': unittest.main()
