# Smart Hotkey Priority: design and test results

## The conflict

Checked against the source of the installed versions, GlazeWM 3.10.1 and Flow Launcher 2.1.4.

- GlazeWM does not use `RegisterHotKey`. It installs a `WH_KEYBOARD_LL` hook and returns 1 for a matching key press, which stops the key for everyone else (`wm-platform/src/platform_impl/windows/keyboard_hook.rs`). It has no per-application condition for shortcuts.
- Flow's result shortcuts are ordinary WPF key bindings on its main window, `D1` to `D9` and `D0` for the tenth result (`Flow.Launcher/MainWindow.xaml`). They work whenever the window receives the key. No plugin API selects a result by number.

So Flow needs no help. GlazeWM just has to miss the key.

## The approach

Windows calls low-level keyboard hooks newest first. A hook has three options:

| Hook does | Focused window | Older hooks, such as GlazeWM |
|---|---|---|
| Calls `CallNextHookEx` | Gets the key if nobody blocks it | See it |
| Returns 1 | Nothing | Nothing |
| Returns 0 without `CallNextHookEx` | **Gets the key** | **Nothing** |

The third option is the whole feature. The real key press reaches Flow, so nothing is injected and nothing can be delivered twice.

The helper installs its hook when the search panel gains focus and removes it when focus leaves. Installing it each time keeps it ahead of GlazeWM even if GlazeWM was restarted. A held digit is delivered once, and its repeats are dropped until release, because Flow may already have closed.

## Why it fails safely

- During normal desktop use no hook is installed, so there is nothing to go wrong.
- If the helper crashes or is killed, Windows removes its hook.
- If a check inside the hook fails, the key is passed on as usual.
- GlazeWM is never contacted or reconfigured, so there is no state to restore. This is the main difference from the abandoned binding-mode beta.

## Rejected

- **Switching GlazeWM binding modes:** failed in the earlier beta and left shortcuts broken.
- **Swallowing the key and injecting another:** GlazeWM would see the injected key too.
- **Moving the shortcuts out of GlazeWM's config:** they would be lost whenever the helper was not running.

## Test results

Windows 11 Pro 10.0.26300, GlazeWM 3.10.1, Flow Launcher 2.1.4, Python 3.14, 13 December 2026. Key presses were simulated with `SendInput`.

With the real Flow Launcher and GlazeWM:

| Situation | Result |
|---|---|
| Feature off, Flow focused, `Alt+2` | Workspace switched and Flow closed (the original problem) |
| Feature on, Flow focused, `Alt+1` to `Alt+6`, 13 presses | The result at that position opened each time; workspace unchanged |
| Feature on, Flow closed, `Alt+2` | Workspace switched |
| Helper killed while on, `Alt+2` | Workspace switched; status reported the stop |
| Turned off, `Alt+2` | Workspace switched |
| Version 1.2.0 ZIP installed over the old beta, then on, status and off run from Flow's search box | Worked; no helper left running after off |

With a stand-in window manager (`tests/live_hotkey_priority.py`): 30 open and close cycles, a window manager restart, a digit held while the panel closes, `Alt+Shift` combinations, and the helper ending when its owner process exits.

Not yet tested: a physical keyboard, restarting Flow or GlazeWM while the feature is on, lock and unlock, sleep and resume, multiple monitors, uninstall and update.
