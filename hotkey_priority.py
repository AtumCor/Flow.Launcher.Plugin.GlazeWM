"""Smart Hotkey Priority: Alt+Number picks a Flow result while Flow's search panel has focus.

GlazeWM listens for shortcuts with a low-level keyboard hook. Windows calls those hooks newest
first, and a hook that returns 0 WITHOUT calling CallNextHookEx lets the key reach the focused
window while older hooks never see it. So a small helper process:

  * installs a hook when Flow's search panel gains focus, which puts it ahead of GlazeWM's;
  * hides only the overlapping number shortcuts from GlazeWM, and Flow receives them natively;
  * removes the hook when the panel loses focus, so nothing is hooked during normal desktop use.

It never talks to GlazeWM, changes its state, injects input, or records keys. If the helper dies,
Windows removes the hook and every shortcut behaves as it did before.
"""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import main as plugin

PLUGIN_ID = '90C7086C-3BE5-45FE-A411-C6AF0CEBC201'
WORKER_ARG = '--hotkey-priority'
NAME = 'Local\\GlazeWM-FlowLauncher-HotkeyPriority'
MUTEX, STOP, READY = NAME + '-Running', NAME + '-Stop', NAME + '-Ready'
KILL_HINT = "Get-CimInstance Win32_Process | ? CommandLine -like '*main.py*--hotkey-priority' | % { Stop-Process -Id $_.ProcessId }"

DISABLED, STARTING, ENABLED, SUSPENDED, ERROR = 'Disabled', 'Starting', 'Enabled', 'Suspended', 'Error'
# What to do with a key: let every program see it, hide it from older hooks, or drop it.
CHAIN, BYPASS, SWALLOW = 'chain', 'bypass', 'swallow'
# Windows repeats a held key at least once a second. Past this, assume its release was missed.
HOLD_SECONDS = 1.5


# --- Which shortcuts overlap ---------------------------------------------------------------------

MODIFIERS = {'alt': 'alt', 'menu': 'alt', 'lalt': 'alt', 'ralt': 'alt', 'lmenu': 'alt', 'rmenu': 'alt',
             'ctrl': 'ctrl', 'control': 'ctrl', 'lctrl': 'ctrl', 'rctrl': 'ctrl',
             'shift': 'shift', 'lshift': 'shift', 'rshift': 'shift',
             'win': 'win', 'lwin': 'win', 'rwin': 'win', 'cmd': 'win', 'lcmd': 'win', 'rcmd': 'win'}


def parse_modifiers(names):
    """Generic modifier names as a set, or None if something else is in there."""
    found = {MODIFIERS.get(name.strip().casefold()) for name in names}
    return None if None in found else frozenset(found)


def overlapping_keys(config, modifiers):
    """Virtual-key codes of the top-row digits GlazeWM binds with exactly Flow's result modifiers."""
    groups = [config, *(config.get('binding_modes') or [])]
    keys = set()
    for group in groups:
        for binding in group.get('keybindings') or []:
            for combo in binding.get('bindings') or []:
                *held, trigger = str(combo).casefold().split('+')
                trigger = trigger.strip()
                digit = trigger[1:] if len(trigger) == 2 and trigger[0] == 'd' else trigger
                if digit in tuple('0123456789') and parse_modifiers(held) == modifiers:
                    keys.add(ord(digit))
    return frozenset(keys)


def flow_data_dir():
    # Installed at <data>/Plugins/<this folder>, which also covers portable installs.
    beside = plugin.HERE.parent.parent
    if plugin.HERE.parent.name.casefold() == 'plugins' and (beside / 'Settings').is_dir():
        return beside
    return Path(os.environ.get('APPDATA', '')) / 'FlowLauncher'


def flow_settings_path():
    return flow_data_dir() / 'Settings' / 'Settings.json'


def load_shortcuts():
    """(modifiers, keys, plugin_enabled) from Flow's settings and the GlazeWM config."""
    try:
        settings = json.loads(flow_settings_path().read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as e:
        raise RuntimeError(f"Flow Launcher's settings could not be read: {flow_settings_path()}") from e
    modifiers = parse_modifiers((settings.get('OpenResultModifiers') or 'Alt').split('+'))
    if not modifiers:
        raise RuntimeError("Flow Launcher's result shortcut uses an unsupported modifier.")
    entry = ((settings.get('PluginSettings') or {}).get('Plugins') or {}).get(PLUGIN_ID) or {}
    return modifiers, overlapping_keys(plugin.config_data(), modifiers), not entry.get('Disabled', False)


def describe(modifiers, keys):
    prefix = '+'.join(m.title() for m in ('ctrl', 'alt', 'shift', 'win') if m in modifiers)
    digits = ''.join(sorted(chr(k) for k in keys))
    if len(digits) > 2 and digits in '0123456789':
        digits = f'{digits[0]}-{digits[-1]}'
    else:
        digits = '/'.join(digits)
    return f'{prefix}+{digits}'


# --- Routing decision (no Windows calls, so it can be tested directly) ---------------------------

class Router:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.modifiers = frozenset()
        self.keys = frozenset()
        self.held = {}

    def on_key(self, key, down, modifiers, panel_active):
        """`modifiers` and `panel_active` are callables, so ordinary typing costs nothing extra."""
        if key not in self.keys and key not in self.held:
            return CHAIN
        if not down:
            self.held.pop(key, None)
            return CHAIN
        now = self.clock()
        if key in self.held and now - self.held[key] < HOLD_SECONDS:
            # Auto-repeat of a press Flow already received. Flow may have closed by now, so passing
            # it on would open a second result or switch workspaces.
            self.held[key] = now
            return SWALLOW
        self.held.pop(key, None)
        if modifiers() == self.modifiers and panel_active():
            self.held[key] = now
            return BYPASS
        return CHAIN

    def holding(self):
        now = self.clock()
        self.held = {k: t for k, t in self.held.items() if now - t < HOLD_SECONDS}
        return bool(self.held)


# --- Windows API ---------------------------------------------------------------------------------

user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
dwmapi = ctypes.WinDLL('dwmapi')

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
EVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
                               wintypes.LONG, wintypes.DWORD, wintypes.DWORD)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [('vkCode', wintypes.DWORD), ('scanCode', wintypes.DWORD), ('flags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ctypes.c_size_t)]


def _declare(dll, name, restype, *argtypes):
    function = getattr(dll, name)
    function.restype, function.argtypes = restype, argtypes


_declare(user32, 'SetWindowsHookExW', wintypes.HHOOK, ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD)
_declare(user32, 'CallNextHookEx', LRESULT, wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_declare(user32, 'UnhookWindowsHookEx', wintypes.BOOL, wintypes.HHOOK)
_declare(user32, 'SetWinEventHook', wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, EVENTPROC,
         wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
_declare(user32, 'UnhookWinEvent', wintypes.BOOL, wintypes.HANDLE)
_declare(user32, 'GetForegroundWindow', wintypes.HWND)
_declare(user32, 'GetWindowThreadProcessId', wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_declare(user32, 'GetClassNameW', ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_declare(user32, 'GetWindowTextW', ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_declare(user32, 'GetWindowLongW', wintypes.LONG, wintypes.HWND, ctypes.c_int)
_declare(user32, 'IsWindowVisible', wintypes.BOOL, wintypes.HWND)
_declare(user32, 'GetAsyncKeyState', ctypes.c_short, ctypes.c_int)
_declare(user32, 'EnumWindows', wintypes.BOOL, ENUMPROC, wintypes.LPARAM)
_declare(user32, 'PeekMessageW', wintypes.BOOL, ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
         wintypes.UINT, wintypes.UINT)
_declare(user32, 'DispatchMessageW', LRESULT, ctypes.POINTER(wintypes.MSG))
_declare(user32, 'MsgWaitForMultipleObjects', wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
         wintypes.BOOL, wintypes.DWORD, wintypes.DWORD)
_declare(dwmapi, 'DwmGetWindowAttribute', ctypes.c_long, wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
_declare(kernel32, 'GetModuleHandleW', wintypes.HMODULE, wintypes.LPCWSTR)
_declare(kernel32, 'OpenProcess', wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_declare(kernel32, 'QueryFullProcessImageNameW', wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
         ctypes.POINTER(wintypes.DWORD))
_declare(kernel32, 'CreateMutexW', wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_declare(kernel32, 'OpenMutexW', wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
_declare(kernel32, 'CreateEventW', wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
_declare(kernel32, 'OpenEventW', wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
_declare(kernel32, 'SetEvent', wintypes.BOOL, wintypes.HANDLE)
_declare(kernel32, 'WaitForSingleObject', wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)
_declare(kernel32, 'CloseHandle', wintypes.BOOL, wintypes.HANDLE)

WH_KEYBOARD_LL = 13
KEY_DOWN = (0x100, 0x104)  # WM_KEYDOWN, WM_SYSKEYDOWN
SYNCHRONIZE, EVENT_MODIFY_STATE, PROCESS_QUERY_LIMITED = 0x100000, 0x2, 0x1000
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0, WAIT_FAILED, INFINITE, QS_ALLINPUT = 0, 0xFFFFFFFF, 0xFFFFFFFF, 0x04FF
EVENT_FOREGROUND = (0x0003, 0x0003)
EVENT_SHOW_HIDE = (0x8002, 0x8003)
EVENT_CLOAK_UNCLOAK = (0x8017, 0x8018)
GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TOOLWINDOW, DWMWA_CLOAKED = -20, 0x80000, 0x80, 14
MODIFIER_KEYS = {'shift': (0x10,), 'ctrl': (0x11,), 'alt': (0x12,), 'win': (0x5B, 0x5C)}


def held_modifiers():
    return frozenset(name for name, codes in MODIFIER_KEYS.items()
                     if any(user32.GetAsyncKeyState(code) & 0x8000 for code in codes))


def window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def is_search_panel(hwnd):
    """Flow's Settings, message boxes and helper windows share its process, so check the window itself."""
    text = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, text, 64)
    if not text.value.startswith('HwndWrapper[Flow.Launcher'):
        return False
    user32.GetWindowTextW(hwnd, text, 64)
    style = WS_EX_LAYERED | WS_EX_TOOLWINDOW
    return text.value == 'Flow.Launcher' and user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & style == style


def search_panel_active(flow_pid):
    hwnd = user32.GetForegroundWindow()
    if not hwnd or window_pid(hwnd) != flow_pid or not user32.IsWindowVisible(hwnd) or not is_search_panel(hwnd):
        return False
    # Flow cloaks the panel slightly before it really hides it.
    cloaked = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return not cloaked.value


def process_name(pid):
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
    if not handle:
        return ''
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
        return os.path.basename(path.value).casefold()
    finally:
        kernel32.CloseHandle(handle)


def find_flow():
    """Process ID of the running Flow Launcher, or 0."""
    found = []

    @ENUMPROC
    def visit(hwnd, _):
        if is_search_panel(hwnd) and process_name(window_pid(hwnd)) == 'flow.launcher.exe':
            found.append(window_pid(hwnd))
        return not found

    user32.EnumWindows(visit, 0)
    return found[0] if found else 0


# --- Helper process ------------------------------------------------------------------------------

class Listener:
    """Owns the hooks. Everything, callbacks included, runs on the thread that calls run()."""

    def __init__(self, flow_pid, load=load_shortcuts, panel_active=None, report=None):
        self.load = load
        self.panel_active = panel_active or (lambda: search_panel_active(flow_pid))
        self.report = report or (lambda state, detail: None)
        self.flow_pid = flow_pid
        self.router = Router()
        self.hook = None
        self.was_active = False
        self.stamp = None
        self.finished = False
        # ctypes callbacks must stay referenced for as long as Windows may call them.
        self.on_key = HOOKPROC(self._on_key)
        self.on_event = EVENTPROC(lambda *_: None)  # only wakes run(), which calls refresh()

    def _on_key(self, code, message, data):
        try:
            if code == 0:
                key = ctypes.cast(data, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents.vkCode
                decision = self.router.on_key(key, message in KEY_DOWN, held_modifiers, self.panel_active)
                if decision == BYPASS:
                    return 0
                if decision == SWALLOW:
                    return 1
        except Exception:
            pass  # any doubt: behave as if this hook were not here
        return user32.CallNextHookEx(None, code, message, data)

    def reload(self):
        """Pick up edits to either program's shortcuts. Runs when the panel opens, not per key."""
        if not (plugin.HERE / 'plugin.json').is_file():
            self.finished = True
            return
        stamp = tuple(p.stat().st_mtime_ns if p.is_file() else 0 for p in (plugin.config_path(), flow_settings_path()))
        if stamp == self.stamp:
            return
        self.stamp = stamp
        try:
            self.router.modifiers, self.router.keys, enabled = self.load()
        except Exception as e:
            self.router.keys = frozenset()
            self.report(SUSPENDED, f'{str(e)[:250]} Normal shortcuts are active.')
            return
        if not enabled:
            self.router.keys = frozenset()
            self.finished = True
        elif self.router.keys:
            self.report(ENABLED, describe(self.router.modifiers, self.router.keys))
        else:
            self.report(SUSPENDED, 'GlazeWM and Flow Launcher no longer share any number shortcuts.')

    def refresh(self):
        active = self.panel_active()
        if active and not self.was_active:
            self.reload()
            # Reinstall on every open: the newest hook runs first, even if GlazeWM restarted since.
            self.unhook()
        if active and self.router.keys and not self.finished:
            if not self.hook:
                self.hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self.on_key, kernel32.GetModuleHandleW(None), 0)
                if not self.hook:
                    raise ctypes.WinError(ctypes.get_last_error())
        elif not self.router.holding():
            self.unhook()
        self.was_active = active

    def unhook(self):
        if self.hook:
            user32.UnhookWindowsHookEx(self.hook)
            self.hook = None

    def run(self, handles, on_ready=lambda: None):
        """Block until one of `handles` is signaled (returns its index) or the plugin is gone (None)."""
        events = []
        try:
            for (first, last), pid in ((EVENT_FOREGROUND, 0), (EVENT_SHOW_HIDE, self.flow_pid),
                                       (EVENT_CLOAK_UNCLOAK, self.flow_pid)):
                event = user32.SetWinEventHook(first, last, None, self.on_event, pid, 0, 0)
                if not event:
                    raise RuntimeError('Windows refused to report focus changes.')
                events.append(event)
            self.reload()
            self.refresh()
            on_ready()
            array = (wintypes.HANDLE * len(handles))(*handles)
            message = wintypes.MSG()
            while not self.finished:
                wait = 250 if self.router.held else INFINITE
                signaled = user32.MsgWaitForMultipleObjects(len(handles), array, False, wait, QS_ALLINPUT)
                if signaled == WAIT_FAILED:
                    raise ctypes.WinError(ctypes.get_last_error())
                if WAIT_OBJECT_0 <= signaled < WAIT_OBJECT_0 + len(handles):
                    return signaled - WAIT_OBJECT_0
                while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    user32.DispatchMessageW(ctypes.byref(message))
                self.refresh()
        finally:
            self.unhook()
            for event in events:
                user32.UnhookWinEvent(event)


def run_worker():
    """Entry point of the helper. Its handles and hooks are released by Windows however it ends."""
    if not kernel32.CreateMutexW(None, False, MUTEX) or ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return 0  # one helper per Windows session
    stop = kernel32.CreateEventW(None, True, False, STOP)
    ready = kernel32.CreateEventW(None, True, False, READY)
    flow_pid = 0
    try:
        flow_pid = find_flow()
        flow = kernel32.OpenProcess(SYNCHRONIZE, False, flow_pid) if flow_pid else None
        if not flow or not stop or not ready:
            raise RuntimeError("Flow Launcher's search window was not found.")
        write_status(STARTING, '', flow_pid)
        listener = Listener(flow_pid, report=lambda state, detail: write_status(state, detail, flow_pid))
        listener.run([flow, stop], on_ready=lambda: kernel32.SetEvent(ready))
        write_status(DISABLED, '', flow_pid)
        return 0
    except Exception as e:
        write_status(ERROR, str(e)[:250], flow_pid)
        return 1


# --- Status and control, used by `glaze hotkeys` -------------------------------------------------

def status_path():
    # Flow offers to delete this folder when the plugin is uninstalled.
    return flow_data_dir() / 'Settings' / 'Plugins' / 'GlazeWM' / 'hotkey-priority.json'


def write_status(state, detail='', flow_pid=0):
    """Keeps only the latest state: no history, keys, searches or window titles."""
    try:
        path = status_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'state': state, 'detail': detail, 'flow': flow_pid, 'helper': os.getpid(),
                                    'time': time.strftime('%Y-%m-%d %H:%M:%S')}), encoding='utf-8')
    except OSError:
        pass  # diagnostics only


def read_status():
    try:
        data = json.loads(status_path().read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def running():
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, MUTEX)
    if handle:
        kernel32.CloseHandle(handle)
    return bool(handle)


def ready():
    handle = kernel32.OpenEventW(SYNCHRONIZE, False, READY)
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(handle)


def status():
    """(state, detail), from local state only. Never asks GlazeWM."""
    saved = read_status()
    state, detail = saved.get('state'), str(saved.get('detail') or '')
    if running():
        return (state, detail) if ready() and state in (ENABLED, SUSPENDED) else (STARTING, '')
    if state not in (None, DISABLED) and saved.get('flow') == find_flow():
        return ERROR, detail if state == ERROR else 'The helper stopped unexpectedly.'
    return DISABLED, ''


def enable(timeout=8):
    if running() and ready():
        return 'Already on.'
    modifiers, keys, _ = load_shortcuts()
    if not keys:
        raise RuntimeError('GlazeWM and Flow Launcher do not share any number shortcuts, so there is nothing to fix.')
    if not find_flow():
        raise RuntimeError("Flow Launcher's search window was not found. This Flow version may not be supported.")
    helper = subprocess.Popen(
        [sys.executable, str(plugin.HERE / 'main.py'), WORKER_ARG],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=0x08000200, close_fds=True,
        cwd=str(Path.home()),  # do not lock the plugin folder against updates
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ready():
            return f'{describe(modifiers, keys)} now opens results while Flow is focused. Off again when Flow exits.'
        if helper.poll() is not None and not running():
            raise RuntimeError(read_status().get('detail') or 'The hotkey helper could not start.')
        time.sleep(.05)
    helper.kill()
    raise RuntimeError('The hotkey helper did not start in time and was stopped. Normal shortcuts are active.')


def disable(timeout=3):
    deadline = time.monotonic() + timeout
    while running():
        stop = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, STOP)
        if stop:
            kernel32.SetEvent(stop)
            kernel32.CloseHandle(stop)
        if time.monotonic() > deadline:
            raise RuntimeError('The hotkey helper is not responding. Exit Flow Launcher, or run this in PowerShell:\n' + KILL_HINT)
        time.sleep(.05)
    write_status(DISABLED)
    return 'Off. Every shortcut goes to GlazeWM again.'


def results(text):
    state, detail = status()
    explain = {
        DISABLED: 'GlazeWM gets every number shortcut, even while Flow is open.',
        STARTING: 'The helper is starting. Search again in a moment.',
        ENABLED: f'{detail} opens results while Flow is focused, and switches workspaces otherwise.',
        SUSPENDED: detail,
        ERROR: f'{detail} Normal shortcuts are active. Turn it on again to retry.',
    }[state]
    info = plugin.result(f'Smart Hotkey Priority: {state}', explain, 100)
    on = plugin.result('Turn on Smart Hotkey Priority', 'Number shortcuts open Flow results while Flow is focused. Lasts until Flow exits.',
                       90, ['hotkeys', 'on'])
    off = plugin.result('Turn off Smart Hotkey Priority', 'Stop the helper and give every shortcut back to GlazeWM.',
                        90, ['hotkeys', 'off'])
    word = text.strip().casefold()
    if word == 'on':
        return [info if state in (ENABLED, SUSPENDED) else on]
    if word == 'off':
        return [info if state == DISABLED else off]
    if word and not 'status'.startswith(word):
        return [plugin.result('Unknown hotkeys option', 'Try glaze hotkeys on, off or status.', 1)]
    return [info, on if state in (DISABLED, ERROR) else off]
