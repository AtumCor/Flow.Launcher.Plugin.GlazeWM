# GlazeWM for Flow Launcher

Unofficial Windows integration for [GlazeWM](https://github.com/glzr-io/glazewm) and [Flow Launcher](https://github.com/Flow-Launcher/Flow.Launcher).

## Commands

Type `glaze ` in Flow Launcher (including the space).

| Query | Action |
|---|---|
| `glaze bring chrome` | Move a matching window from another workspace to the workspace captured when searching, then focus it |
| `glaze focus discord` | Focus a matching managed window |
| `glaze ws 3` | Switch to workspace 3 |
| `glaze keys fullscreen` | Search configured keyboard shortcuts, including binding modes |
| `glaze config` | Open the configuration directory or YAML file |
| `glaze hotkeys` | Turn Smart Hotkey Priority on or off, and see its status |

Requires Windows, a running GlazeWM with its v3 CLI, and Flow Launcher's Python runtime. The config and keys commands work without GlazeWM running. The default config path is `~/.glzr/glazewm/config.yaml`; if you use a custom `--config` path, set `GLAZEWM_CONFIG_PATH` to that file in the Windows user environment and restart Flow. `GLAZEWM_CLI` can override CLI detection. The plugin does not edit configuration or send data to external services. Key lookup reads YAML on disk; reload GlazeWM to apply edits. Workspace listing includes configured empty workspaces when the config is readable.

## Smart Hotkey Priority (beta)

GlazeWM and Flow Launcher both use `Alt+Number` by default, and GlazeWM normally wins. With this feature on, the same keys depend on where you are:

| | `Alt+2` | `Alt+Shift+2` |
|---|---|---|
| Flow's search panel is focused | Opens the second result | GlazeWM, as before |
| Anywhere else | Switches to workspace 2 | GlazeWM, as before |

It is off by default. Run `glaze hotkeys on` to start it and `glaze hotkeys off` to stop it. It also stops when Flow exits, so turn it on again after restarting Flow. There is nothing to add to either configuration. It works with results from every plugin.

Only top-row digits that GlazeWM binds with exactly Flow's "open result" modifier are affected. Both settings are read again when you open Flow, so changes are picked up automatically.

**How it works.** While the search panel is focused, a small helper process adds a Windows keyboard hook that hides those few shortcuts from GlazeWM. The hook is removed as soon as the panel loses focus. The helper never sends commands to GlazeWM, changes its settings, simulates key presses, or records what you type. See [docs/smart-hotkey-priority.md](docs/smart-hotkey-priority.md) for the details and test results.

**If something goes wrong.** Your normal shortcuts come back whenever the helper stops, for any reason. Use `glaze hotkeys off`, exit Flow Launcher, or stop only the helper from PowerShell:

```powershell
Get-CimInstance Win32_Process | ? CommandLine -like '*main.py*--hotkey-priority' | % { Stop-Process -Id $_.ProcessId }
```

**Limitations.** Other tools that use keyboard hooks, such as AutoHotkey or PowerToys, also do not see those few shortcuts while the panel is focused. Some security software may flag a keyboard hook. Turn the feature off before uninstalling the plugin, or restart Flow afterwards.

## Install

Download the release ZIP, then use `pm install <absolute ZIP path>` in Flow Launcher (versions supporting local ZIP installs). Alternatively, quit Flow and extract the ZIP into `%APPDATA%/FlowLauncher/Plugins/GlazeWM-1.2.0/` so `plugin.json` is directly inside that folder. Relaunch Flow. Remove the previous three local prototype plugins if installed. Set up Python in Flow if prompted. No separate pip install is needed for the release package.

## Development

Python 3.10+ recommended. `python -m pip install -r requirements.txt` then `python -m unittest discover -s tests -v`. To try a query, run `python main.py '{"method":"query","parameters":["keys fullscreen"]}'` (PowerShell quoting may differ). Tests use mocked CLI responses; a live Windows smoke test is required before public release. `python tests/live_hotkey_priority.py` checks Smart Hotkey Priority with real keyboard hooks; it takes focus for about 20 seconds.

## Release

Push a version tag matching `plugin.json` (e.g. `v1.2.0`). GitHub Actions tests, packages and publishes the release ZIP. The store submission manifest is provided separately; submit it only after the public release URL and icon work. This plugin is independent of both upstream projects.
