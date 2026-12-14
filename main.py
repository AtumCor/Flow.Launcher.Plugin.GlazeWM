"""Unofficial Flow Launcher integration for GlazeWM."""
import ctypes
import difflib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid
from functools import lru_cache

HERE = Path(__file__).resolve().parent
ICON = str(HERE / 'icon.png')
sys.path.insert(0, str(HERE / 'lib'))
COMMANDS = {'bring': 'Bring a window to this workspace', 'focus': 'Find and focus a window', 'ws': 'List and switch workspaces', 'keys': 'Search configured keyboard shortcuts', 'config': 'Open the GlazeWM configuration folder', 'hotkeys': 'Let number shortcuts open results while Flow is open'}

@lru_cache(maxsize=1)
def executable():
    override = os.environ.get('GLAZEWM_CLI')
    if override and Path(override).is_file():
        return override
    for name in ('glazewm-cli.exe', 'glazewm.exe'):
        found = shutil.which(name)
        if found:
            return found
    for env in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA'):
        root = os.environ.get(env)
        if not root:
            continue
        for directory in ('glzr/GlazeWM', 'GlazeWM', 'Programs/GlazeWM', 'Programs/glzr/GlazeWM'):
            for name in ('glazewm-cli.exe', 'glazewm.exe'):
                candidate = Path(root) / directory / name
                if candidate.is_file():
                    return str(candidate)
    if os.name == 'nt':
        try:
            output = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',
                '(Get-Process -Name glazewm -ErrorAction SilentlyContinue | Select-Object -First 1).Path'],
                capture_output=True, text=True, timeout=4, creationflags=0x08000000)
            path = output.stdout.strip()
            if path and Path(path).is_file():
                cli = Path(path).with_name('glazewm-cli.exe')
                return str(cli if cli.is_file() else Path(path))
        except (OSError, subprocess.TimeoutExpired):
            pass
    raise RuntimeError('GlazeWM CLI not found. Start GlazeWM or set GLAZEWM_CLI to its executable path.')

def glaze(*args):
    p = subprocess.run([executable(), *args], capture_output=True, timeout=5,
                       encoding='utf-8', errors='replace', creationflags=0x08000000 if os.name == 'nt' else 0)
    try:
        data = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError((p.stderr or p.stdout or 'GlazeWM did not return JSON. Is it running?').strip()[:350])
    if p.returncode or not data.get('success'):
        raise RuntimeError(str(data.get('error') or p.stderr or 'GlazeWM command failed.')[:350])
    return data.get('data')

def windows(node):
    if node.get('type') == 'window':
        yield node
    else:
        for child in node.get('children', []):
            yield from windows(child)

def state():
    data = glaze('query', 'workspaces')
    workspaces = data.get('workspaces', [])
    current = next((w for w in workspaces if w.get('hasFocus')), None)
    if current is None:
        current = next((w for w in workspaces if any(n.get('hasFocus') for n in windows(w))), None)
    return workspaces, current

def score(query, *fields):
    q = query.casefold().strip()
    if not q:
        return 50
    strings = [str(s or '').casefold() for s in fields]
    combined = ' '.join(strings)
    if any(q == s for s in strings): return 100
    if any(s.startswith(q) for s in strings): return 95
    if q in combined: return 85
    if all(t in combined for t in q.split()): return 75
    if len(q) < 3: return 0
    best = max((difflib.SequenceMatcher(None,q,s).ratio() for s in strings + combined.split()), default=0)
    return int(best*70) if best >= .65 else 0

def result(title, subtitle, points=50, action=None):
    r = {'Title': title, 'SubTitle': subtitle, 'IcoPath': ICON, 'Score': points}
    if action:
        r['JsonRPCAction'] = {'method':'execute', 'parameters':action, 'dontHideAfterAction':False}
    return r

def config_path():
    override = os.environ.get('GLAZEWM_CONFIG_PATH')
    return Path(os.path.expandvars(override)).expanduser() if override else Path.home() / '.glzr' / 'glazewm' / 'config.yaml'

def config_data():
    import yaml
    path = config_path()
    if not path.is_file():
        raise RuntimeError(f'Config not found: {path}. Set GLAZEWM_CONFIG_PATH if using a custom file.')
    return yaml.safe_load(path.read_text(encoding='utf-8-sig')) or {}

def key_results(text):
    config = config_data()
    groups = [('Global', config.get('keybindings', []))]
    groups.extend((str(mode.get('name', 'Mode')), mode.get('keybindings', [])) for mode in config.get('binding_modes', []))
    rows = []
    for mode, bindings in groups:
        for binding in bindings:
            commands = '; '.join(str(c) for c in binding.get('commands', []))
            for key in binding.get('bindings', []):
                key = str(key)
                readable = commands.replace('-', ' ')
                points = score(text, key, commands, readable, mode)
                if points:
                    r = result(key, f'{commands} · {mode}', points)
                    r['CopyText'] = key
                    rows.append(r)
    return sorted(rows, key=lambda r: (-r['Score'], r['Title']))[:100] or [result('No matching shortcuts', 'Try another search.', 1)]

def query(text):
    parts = text.strip().split(maxsplit=1)
    mode = parts[0].casefold() if parts else ''
    text = parts[1] if len(parts) > 1 else ''
    if mode not in COMMANDS:
        rows = []
        for name, desc in COMMANDS.items():
            if mode and not name.startswith(mode): continue
            r = result('glaze ' + name, desc, 60)
            r['JsonRPCAction'] = {'method':'Flow.Launcher.ChangeQuery','parameters':['glaze '+name+' ',True],'dontHideAfterAction':True}
            rows.append(r)
        return rows or [result('Unknown GlazeWM command', 'Try glaze bring, focus, ws, keys, config or hotkeys.', 1)]
    if mode == 'config':
        path = config_path()
        return [result('Open GlazeWM configuration folder', str(path.parent), 100, ['config','']),
                result('Open GlazeWM config file', str(path), 90, ['config_file',''])]
    if mode == 'keys':
        return key_results(text)
    if mode == 'hotkeys':
        import hotkey_priority  # optional feature: loaded only when asked for
        return hotkey_priority.results(text)
    workspaces, current = state()
    rows = []
    if mode == 'ws':
        configured = []
        try:
            configured = config_data().get('workspaces', [])
        except Exception:
            pass
        active_names = {str(w['name']) for w in workspaces}
        choices = workspaces + [w for w in configured if str(w.get('name')) not in active_names]
        for ws in choices:
            name = str(ws['name']); display = ws.get('displayName') or ws.get('display_name') or name
            points = score(text, name, display)
            if not points: continue
            if ws is current: points += 1
            count = sum(1 for _ in windows(ws))
            label = f'Workspace {name}' + (f' — {display}' if display != name else '')
            sub = f'{count} managed window(s)' + (' · Current workspace' if ws is current else ' · Switch to workspace')
            rows.append(result(label, sub, points, ['workspace',name,''] if ws is not current else None))
    else:
        if mode == 'bring' and current is None:
            raise RuntimeError('No focused GlazeWM workspace found. Focus a managed window and reopen Flow.')
        for ws in workspaces:
            if mode == 'bring' and ws is current: continue
            name = str(ws['name']); display = ws.get('displayName') or ws.get('display_name') or name
            for win in windows(ws):
                process = win.get('processName') or ''
                if process.lower().split('.exe')[0] in ('flow.launcher','flowlauncher','glazewm','yasb','zebar'):
                    continue
                title = win.get('title') or process or 'Untitled window'
                points = score(text, title, process, name, display)
                if not points: continue
                dest = str(current['name']) if mode == 'bring' else ''
                sub = f'{process} · Workspace {name}' + (f' → {dest}' if dest else ' · Focus window')
                if (win.get('state') or {}).get('type') == 'minimized': sub += ' · Minimized'
                rows.append(result(title, sub, points, [mode, str(win['id']), dest]))
    rows.sort(key=lambda x: (-x['Score'], x['Title'].casefold()))
    if not rows:
        msg = 'No matching windows in other workspaces' if mode == 'bring' else 'No matching active workspaces' if mode == 'ws' else 'No matching managed windows'
        return [result(msg, 'Try a shorter search or open another application.', 1)]
    return rows[:100]

def execute(action, target, destination=''):
    if action in ('config', 'config_file'):
        path = config_path()
        path = path.parent if action == 'config' else path
        if not path.exists():
            raise RuntimeError(f'Path not found: {path}')
        os.startfile(str(path))
        return
    if action == 'hotkeys':
        import hotkey_priority
        return {'on': hotkey_priority.enable, 'off': hotkey_priority.disable}[target]()
    if action not in ('bring','focus','workspace'):
        raise RuntimeError('Invalid action.')
    if action == 'bring':
        time.sleep(.15)
    workspaces, current = state()
    if action == 'workspace':
        if not any(str(w['name']) == target for w in workspaces):
            if not any(str(w.get('name')) == target for w in config_data().get('workspaces', [])):
                raise RuntimeError('That workspace is no longer configured.')
        if current is None or str(current['name']) != target:
            glaze('command','focus','--workspace',target)
        return
    uuid.UUID(target)
    source = next((w for w in workspaces if any(n.get('id') == target for n in windows(w))), None)
    if source is None:
        raise RuntimeError('That window has closed or is no longer managed.')
    if action == 'focus':
        # Reveal the target workspace before focusing its specific window.
        # Avoid refocusing the current workspace (some configs toggle on refocus).
        if current is None or str(current['name']) != str(source['name']):
            glaze('command', 'focus', '--workspace', str(source['name']))
            time.sleep(.25)
        glaze('command', 'focus', '--container-id', target)
        return
    if action == 'bring':
        if not any(str(w['name']) == destination for w in workspaces):
            raise RuntimeError('The destination workspace is no longer active. Run bring again.')
        if str(source['name']) != destination:
            glaze('command','--id',target,'move','--workspace',destination)
    glaze('command','focus','--container-id',target)

def defer_focus(args):
    # Return to Flow immediately so it can hide before changing focus.
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), '--deferred-focus', json.dumps(args)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=0x08000200 if os.name == 'nt' else 0,
        close_fds=True,
    )


def run_deferred_focus(raw):
    try:
        args = json.loads(raw)
        if not isinstance(args, list) or not args or args[0] not in ('focus', 'workspace'):
            raise RuntimeError('Invalid deferred action.')
        time.sleep(.5)
        execute(*args)
    except Exception as e:
        if os.name == 'nt':
            ctypes.windll.user32.MessageBoxW(None, str(e), 'GlazeWM for Flow Launcher', 0x10)


def main():
    method = ''
    try:
        raw = sys.argv[1] if len(sys.argv) > 1 else sys.stdin.readline()
        request = json.loads(raw)
        method = request.get('method','')
        args = request.get('parameters', []) or []
        if method == 'query':
            response = {'result':query(str(args[0]) if args else '')}
        elif method == 'execute':
            message = None
            if args and args[0] in ('focus', 'workspace'):
                defer_focus(args)
            else:
                message = execute(*args)
            response = {'result':None}
            if message:
                response = {'method':'Flow.Launcher.ShowMsg', 'parameters':['Smart Hotkey Priority', message, ICON]}
        else:
            response = {'result':[] if method == 'context_menu' else None}
    except Exception as e:
        if method == 'query':
            response = {'result':[result('GlazeWM integration error',str(e),1)]}
        else:
            if os.name == 'nt':
                ctypes.windll.user32.MessageBoxW(None,str(e),'GlazeWM for Flow Launcher',0x10)
            response = {'result':None}
    print(json.dumps(response,ensure_ascii=True))

if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--deferred-focus':
        run_deferred_focus(sys.argv[2])
    elif sys.argv[1:] == ['--hotkey-priority']:
        import hotkey_priority
        sys.exit(hotkey_priority.run_worker())
    else:
        main()
