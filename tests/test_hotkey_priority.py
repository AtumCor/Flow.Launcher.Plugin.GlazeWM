import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import main
import hotkey_priority as hp

ALT = frozenset({'alt'})
ONE, TWO = ord('1'), ord('2')


class OverlapTest(unittest.TestCase):
    def keys(self, *bindings, modifiers=ALT, **extra):
        config = {'keybindings': [{'commands': ['x'], 'bindings': list(bindings)}], **extra}
        return ''.join(sorted(map(chr, hp.overlapping_keys(config, modifiers))))

    def test_only_exact_digit_shortcuts(self):
        self.assertEqual(self.keys('alt+1', 'Alt + 2', 'lalt+d3', 'alt+0'), '0123')
        self.assertEqual(self.keys('alt+shift+1', 'ctrl+alt+2', 'alt+numpad3', 'alt+f4', 'alt+q', '5', 'alt+w+6'), '')

    def test_follows_flow_modifier(self):
        self.assertEqual(self.keys('alt+1', 'ctrl+2', 'ctrl+alt+3', modifiers=frozenset({'ctrl'})), '2')
        self.assertEqual(self.keys('alt+1', 'ctrl+alt+3', modifiers=frozenset({'ctrl', 'alt'})), '3')

    def test_binding_modes_and_empty_sections(self):
        self.assertEqual(self.keys('alt+1', binding_modes=[{'name': 'm', 'keybindings': [{'bindings': ['alt+4']}]}]), '14')
        self.assertEqual(hp.overlapping_keys({'keybindings': None, 'binding_modes': None}, ALT), frozenset())

    def test_describe(self):
        self.assertEqual(hp.describe(ALT, {ord(c) for c in '123456789'}), 'Alt+1-9')
        self.assertEqual(hp.describe(frozenset({'ctrl', 'alt'}), {ONE, ord('4')}), 'Ctrl+Alt+1/4')


class RouterTest(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.router = hp.Router(clock=lambda: self.now)
        self.router.keys, self.router.modifiers = frozenset({ONE, TWO}), ALT
        self.modifiers, self.active = ALT, True

    def press(self, key=ONE, down=True):
        return self.router.on_key(key, down, lambda: self.modifiers, lambda: self.active)

    def test_routes_overlap_to_flow_once(self):
        self.assertEqual(self.press(), hp.BYPASS)
        self.assertEqual(self.press(down=False), hp.CHAIN)
        self.assertEqual(self.press(), hp.BYPASS)

    def test_everything_else_reaches_glazewm(self):
        self.assertEqual(self.press(ord('Q')), hp.CHAIN)
        self.assertEqual(self.press(ord('3')), hp.CHAIN)
        for held in (set(), {'alt', 'shift'}, {'ctrl', 'alt'}, {'alt', 'win'}, {'shift'}):
            self.modifiers = frozenset(held)
            self.assertEqual(self.press(), hp.CHAIN, held)
        self.modifiers, self.active = ALT, False
        self.assertEqual(self.press(), hp.CHAIN)
        self.assertFalse(self.router.holding())

    def test_held_digit_is_not_repeated_after_flow_closes(self):
        self.assertEqual(self.press(), hp.BYPASS)
        self.active = False
        for _ in range(100):
            self.now += .03
            self.assertEqual(self.press(), hp.SWALLOW)
        self.modifiers = frozenset()  # Alt released first
        self.assertEqual(self.press(), hp.SWALLOW)
        self.assertEqual(self.press(down=False), hp.CHAIN)
        self.modifiers = ALT
        self.assertEqual(self.press(), hp.CHAIN)

    def test_missed_release_does_not_stick(self):
        self.press()
        self.active = False
        self.now += hp.HOLD_SECONDS + .1
        self.assertFalse(self.router.holding())
        self.assertEqual(self.press(), hp.CHAIN)

    def test_two_digits(self):
        self.assertEqual(self.press(ONE), hp.BYPASS)
        self.assertEqual(self.press(TWO), hp.BYPASS)
        self.press(ONE, down=False)
        self.assertEqual(self.press(TWO), hp.SWALLOW)


class ListenerTest(unittest.TestCase):
    """Hook lifetime, with Windows replaced by fakes."""
    def setUp(self):
        self.active, self.reports = False, []
        self.shortcuts = (ALT, frozenset({ONE}), True)
        user32 = patch.object(hp, 'user32').start()
        patch.object(hp.kernel32, 'GetModuleHandleW', return_value=1).start()
        self.addCleanup(patch.stopall)
        self.user32 = user32
        user32.SetWindowsHookExW.side_effect = range(1, 100)
        user32.CallNextHookEx.return_value = 77
        self.listener = hp.Listener(1, load=self.load, panel_active=lambda: self.active,
                                    report=lambda *a: self.reports.append(a))

    def load(self):
        if isinstance(self.shortcuts, Exception):
            raise self.shortcuts
        return self.shortcuts

    def go(self, active):
        self.active = active
        self.listener.refresh()

    def test_hooked_only_while_panel_is_focused(self):
        self.go(False)
        self.user32.SetWindowsHookExW.assert_not_called()
        self.go(True); self.go(True)
        self.assertEqual(self.listener.hook, 1)
        self.go(False)
        self.assertIsNone(self.listener.hook)
        self.user32.UnhookWindowsHookEx.assert_called_once_with(1)
        self.go(True)  # a fresh hook each time keeps it ahead of a restarted GlazeWM
        self.assertEqual(self.listener.hook, 2)

    def test_hook_outlives_panel_only_until_digit_is_released(self):
        self.go(True)
        self.listener.router.held[ONE] = self.listener.router.clock()
        self.go(False)
        self.assertEqual(self.listener.hook, 1)
        self.listener.router.held.clear()
        self.go(False)
        self.assertIsNone(self.listener.hook)

    def test_bad_config_or_no_overlap_leaves_shortcuts_alone(self):
        for shortcuts in (RuntimeError('bad yaml.'), (ALT, frozenset(), True)):
            self.shortcuts, self.listener.stamp = shortcuts, None
            self.go(True)
            self.assertIsNone(self.listener.hook)
            self.assertEqual(self.reports[-1][0], hp.SUSPENDED)
            self.go(False)

    def test_stops_when_plugin_is_disabled_or_removed(self):
        self.shortcuts = (ALT, frozenset({ONE}), False)
        self.go(True)
        self.assertTrue(self.listener.finished)
        self.assertIsNone(self.listener.hook)
        self.listener.finished = False
        with tempfile.TemporaryDirectory() as empty, patch.object(main, 'HERE', Path(empty)):
            self.listener.reload()
        self.assertTrue(self.listener.finished)

    def test_failure_in_callback_passes_key_on(self):
        with patch.object(self.listener.router, 'on_key', side_effect=ValueError):
            key = hp.KBDLLHOOKSTRUCT(ONE)
            self.assertEqual(self.listener._on_key(0, 0x104, hp.ctypes.addressof(key)), 77)


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / 'Settings').mkdir()
        self.settings = root / 'Settings' / 'Settings.json'
        self.settings.write_text(json.dumps({'OpenResultModifiers': 'Alt'}))
        self.config = root / 'config.yaml'
        self.config.write_text("keybindings:\n  - commands: ['focus --workspace 1']\n    bindings: ['alt+1']\n")
        for p in (patch.object(hp, 'flow_data_dir', return_value=root),
                  patch.dict(os.environ, {'GLAZEWM_CONFIG_PATH': str(self.config)}),
                  patch.object(hp, 'MUTEX', hp.MUTEX + '-Test'), patch.object(hp, 'STOP', hp.STOP + '-Test'),
                  patch.object(hp, 'READY', hp.READY + '-Test'),
                  # Nothing here may depend on GlazeWM answering.
                  patch.object(main, 'glaze', side_effect=AssertionError('GlazeWM must not be called'))):
            p.start(); self.addCleanup(p.stop)
        self.flow = patch.object(hp, 'find_flow', return_value=42).start(); self.addCleanup(patch.stopall)

    def test_off_by_default(self):
        with patch.object(hp.subprocess, 'Popen') as popen:
            rows = main.query('hotkeys')
            popen.assert_not_called()
        self.assertIn('Disabled', rows[0]['Title'])
        self.assertEqual(rows[1]['JsonRPCAction']['parameters'], ['hotkeys', 'on'])

    def test_off_is_repeatable(self):
        self.assertEqual(hp.disable(), hp.disable())
        self.assertEqual(hp.status(), (hp.DISABLED, ''))

    def test_enable_refuses_without_prerequisites(self):
        with patch.object(hp.subprocess, 'Popen') as popen:
            self.flow.return_value = 0
            with self.assertRaisesRegex(RuntimeError, 'search window'): hp.enable()
            self.config.write_text('keybindings: []')
            with self.assertRaisesRegex(RuntimeError, 'do not share'): hp.enable()
            self.config.unlink()
            with self.assertRaisesRegex(RuntimeError, 'Config not found'): hp.enable()
            self.settings.write_text('{')
            with self.assertRaisesRegex(RuntimeError, 'settings could not be read'): hp.enable()
            popen.assert_not_called()

    def test_failed_or_stuck_start_is_reported_and_stopped(self):
        with patch.object(hp.subprocess, 'Popen') as popen:
            popen.return_value.poll.return_value = 1
            hp.write_status(hp.ERROR, 'reason here', 42)
            with self.assertRaisesRegex(RuntimeError, 'reason here'): hp.enable()
            popen.return_value.poll.return_value = None
            with self.assertRaisesRegex(RuntimeError, 'in time'): hp.enable(timeout=.1)
            popen.return_value.kill.assert_called_once()

    def test_crash_is_reported_for_this_flow_session_only(self):
        hp.write_status(hp.ENABLED, 'Alt+1', 42)
        self.assertEqual(hp.status()[0], hp.ERROR)
        self.assertEqual(main.query('hotkeys')[1]['JsonRPCAction']['parameters'], ['hotkeys', 'on'])
        self.flow.return_value = 43
        self.assertEqual(hp.status()[0], hp.DISABLED)
        hp.status_path().write_text('not json')
        self.assertEqual(hp.status()[0], hp.DISABLED)

    def test_menu_filter(self):
        self.assertEqual([r['Title'] for r in main.query('hotkeys off')], ['Smart Hotkey Priority: Disabled'])
        self.assertEqual(main.query('hotkeys on')[0]['JsonRPCAction']['parameters'], ['hotkeys', 'on'])
        self.assertIn('Unknown', main.query('hotkeys banana')[0]['Title'])

    def test_action_shows_confirmation(self):
        request = json.dumps({'method': 'execute', 'parameters': ['hotkeys', 'off']})
        with patch.object(main.sys, 'argv', ['main.py', request]), patch('builtins.print') as out:
            main.main()
        response = json.loads(out.call_args[0][0])
        self.assertEqual(response['method'], 'Flow.Launcher.ShowMsg')
        self.assertTrue(all(isinstance(p, str) for p in response['parameters']))


if __name__ == '__main__': unittest.main()
