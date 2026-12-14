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

Requires Windows, a running GlazeWM with its v3 CLI, and Flow Launcher's Python runtime. The config and keys commands work without GlazeWM running. The default config path is `~/.glzr/glazewm/config.yaml`; if you use a custom `--config` path, set `GLAZEWM_CONFIG_PATH` to that file in the Windows user environment and restart Flow. `GLAZEWM_CLI` can override CLI detection. The plugin does not edit configuration or send data to external services. Key lookup reads YAML on disk; reload GlazeWM to apply edits. Workspace listing includes configured empty workspaces when the config is readable.

## Install

Download the release ZIP, then use `pm install <absolute ZIP path>` in Flow Launcher (versions supporting local ZIP installs). Alternatively, quit Flow and extract the ZIP into `%APPDATA%/FlowLauncher/Plugins/GlazeWM-1.1.0/` so `plugin.json` is directly inside that folder. Relaunch Flow. Remove the previous three local prototype plugins if installed. Set up Python in Flow if prompted. No separate pip install is needed for the release package.

## Development

Python 3.10+ recommended. `python -m pip install -r requirements.txt` then `python -m unittest discover -s tests -v`. To try a query, run `python main.py '{"method":"query","parameters":["keys fullscreen"]}'` (PowerShell quoting may differ). Tests use mocked CLI responses; a live Windows smoke test is required before public release.

## Release

Push a version tag matching `plugin.json` (e.g. `v1.1.0`). GitHub Actions tests, packages and publishes the release ZIP. The store submission manifest is provided separately; submit it only after the public release URL and icon work. This plugin is independent of both upstream projects.
