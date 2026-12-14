import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import main

ID = '5755401f-a2fa-4fb7-86ce-d50d51be19eb'
WS = [{'name':'1','type':'workspace','hasFocus':True,'children':[]},
      {'name':'2','type':'workspace','hasFocus':False,'children':[{'type':'split','children':[{'id':ID,'type':'window','title':'Chrome','processName':'chrome','state':{'type':'tiling'}}]}]}]
YAML = '''workspaces:
  - name: '1'
  - name: '2'
  - name: '3'
keybindings:
  - commands: ['toggle-fullscreen']
    bindings: ['alt+f']
binding_modes:
  - name: resize
    keybindings:
      - commands: ['resize --width +2%']
        bindings: ['l', 'right']
'''
class PluginTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'config.yaml'; self.path.write_text(YAML)
        self.env = patch.dict(os.environ, {'GLAZEWM_CONFIG_PATH':str(self.path)}); self.env.start(); self.addCleanup(self.env.stop)
    def test_menu(self):
        self.assertEqual(len(main.query('')),len(main.COMMANDS))
    def test_keys(self):
        self.assertEqual(main.query('keys fullscreen')[0]['Title'],'alt+f')
        self.assertEqual({r['Title'] for r in main.query('keys resize')},{'l','right'})
    def test_config(self):
        rows = main.query('config'); self.assertEqual(rows[0]['SubTitle'],str(self.path.parent))
        with patch.object(os,'startfile',create=True) as start:
            main.execute('config',''); start.assert_called_once_with(str(self.path.parent))
    def test_bring(self):
        with patch.object(main,'glaze',return_value={'workspaces':WS}) as cli, patch.object(main.time,'sleep'):
            row = main.query('bring chrome')[0]; self.assertEqual(row['Title'],'Chrome')
            main.execute(*row['JsonRPCAction']['parameters'])
            cli.assert_any_call('command','--id',ID,'move','--workspace','1')
            cli.assert_any_call('command','focus','--container-id',ID)
    def test_focus(self):
        with patch.object(main,'glaze',return_value={'workspaces':WS}) as cli, patch.object(main.time,'sleep'):
            row=main.query('focus chrome')[0]; main.execute(*row['JsonRPCAction']['parameters'])
            cli.assert_any_call('command','focus','--container-id',ID)
    def test_empty_workspace(self):
        with patch.object(main,'glaze',return_value={'workspaces':WS}) as cli, patch.object(main.time,'sleep'):
            row=main.query('ws 3')[0]; self.assertEqual(row['Title'],'Workspace 3')
            main.execute(*row['JsonRPCAction']['parameters']); cli.assert_any_call('command','focus','--workspace','3')
    def test_same_workspace_focus_does_not_switch(self):
        here = [{'name':'2','hasFocus':True,'children':WS[1]['children']}]
        with patch.object(main,'glaze',return_value={'workspaces':here}) as cli:
            main.execute('focus',ID)
            self.assertEqual([c.args for c in cli.call_args_list][1:],[('command','focus','--container-id',ID)])
    def test_cross_workspace_focus_reveals_workspace_first(self):
        with patch.object(main,'glaze',return_value={'workspaces':WS}) as cli, patch.object(main.time,'sleep'):
            main.execute('focus',ID)
            self.assertEqual([c.args for c in cli.call_args_list][1:],
                [('command','focus','--workspace','2'),('command','focus','--container-id',ID)])
    def test_focus_and_workspace_are_deferred(self):
        for args in (['focus',ID],['workspace','2','']):
            request = main.json.dumps({'method':'execute','parameters':args})
            with patch.object(main.sys,'argv',['main.py',request]), patch('builtins.print'), \
                 patch.object(main,'glaze') as cli, patch.object(main.subprocess,'Popen') as popen:
                main.main()
            cli.assert_not_called()
            self.assertEqual(popen.call_args.args[0][-2:],['--deferred-focus',main.json.dumps(args)])
if __name__ == '__main__': unittest.main()
