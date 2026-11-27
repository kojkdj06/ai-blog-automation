import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from tavily_provider import configured_ledger_path, TavilyProvider
from search_budget import CreditLedger, BudgetError

class ConfigurationTests(unittest.TestCase):
    def test_default_path_stable_across_fresh_process_and_cwd(self):
        root=Path('tavily_provider.py').resolve().parent
        env=os.environ.copy(); env.pop('TAVILY_LEDGER_PATH',None); env['TAVILY_ENABLE_NETWORK']='0'
        code='import sys; sys.path.insert(0,'+repr(str(root))+'); from tavily_provider import configured_ledger_path; print(configured_ledger_path("2026-11"))'
        with tempfile.TemporaryDirectory() as folder:
            result=subprocess.run([sys.executable,'-B','-c',code],cwd=folder,env=env,capture_output=True,text=True,check=True)
        self.assertEqual(Path(result.stdout.strip()),root/'data'/'private'/'tavily_budget_2026-11.sqlite3')
    def test_override_relative_to_project_and_network_stays_disabled(self):
        with tempfile.TemporaryDirectory() as folder, patch('tavily_provider.__file__',str(Path(folder)/'tavily_provider.py')):
            with patch.dict(os.environ,{'TAVILY_LEDGER_PATH':'data/private/custom.sqlite3','TAVILY_ENABLE_NETWORK':'0'}):
                provider=TavilyProvider.from_environment()
                self.assertEqual(provider.ledger.path,Path(folder).resolve()/'data'/'private'/'custom.sqlite3')
                self.assertFalse(provider.enabled)
                self.assertFalse(provider.ledger.path.exists())
    def test_exact_1000_credit_boundary_and_no_reinitialize(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'ledger.sqlite3'
            ledger=CreditLedger.initialize(path,'2026-11',1000,used=799)
            ledger.issue('first','binding')
            ledger.issue('next','binding')
            ledger.reserve(1, approval_id='first', binding='binding')
            with self.assertRaises(BudgetError): ledger.reserve(1, approval_id='next', binding='binding')
            before=path.read_bytes()
            with self.assertRaises(FileExistsError): CreditLedger.initialize(path,'2026-11',1000)
            self.assertEqual(path.read_bytes(),before)
    def test_git_exclusions_using_disposable_repository(self):
        rules=Path('.gitignore').read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); (root/'.gitignore').write_bytes(rules)
            subprocess.run(['git','init','--quiet',str(root)],check=True,capture_output=True)
            names=['data/private/tavily_budget_2026-11.sqlite3','data/private/tavily_budget_2026-11.sqlite3-wal',
                   '.env','.env.local','.streamlit/secrets.toml','backups/old/app.py','.venv/Scripts/python.exe']
            for name in names:
                result=subprocess.run(['git','-C',str(root),'check-ignore','--quiet','--',name],capture_output=True)
                self.assertEqual(result.returncode,0,name)
            self.assertEqual(subprocess.run(['git','-C',str(root),'check-ignore','--quiet','--','tavily_provider.py'],capture_output=True).returncode,1)

if __name__=='__main__': unittest.main()
