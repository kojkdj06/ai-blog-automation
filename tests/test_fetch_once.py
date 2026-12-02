import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from fetch_once import main
from storage_safety import evaluate_storage
from http_fetcher import HTTPDocumentFetcher

HTML=b'<!doctype html><html><body>offline fixture</body></html>'

class Response:
    status=200
    peer_ip='8.8.8.8'
    headers={'content-type':'text/html'}
    def __init__(self): self.done=False
    def read(self,size):
        if self.done: return b''
        self.done=True; return HTML
    def close(self): pass

class CLITests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.target=Path(self.tmp.name)/'documents'
        self.reports=[]
        self.factory=Mock(side_effect=AssertionError('fetcher should not be created'))
    def inspect(self): return {'safe':True,'target':str(self.target),'target_exists':self.target.exists()}
    def run_cli(self,args,inspector=None,factory=None):
        return main(args,inspector=inspector or self.inspect,fetcher_factory=factory or self.factory,output=self.reports.append)
    def test_default_inspection_no_network_no_creation(self):
        with patch('socket.getaddrinfo',side_effect=AssertionError('DNS')),patch('socket.socket.connect',side_effect=AssertionError('HTTP')):
            self.assertEqual(self.run_cli([]),0)
        self.factory.assert_not_called(); self.assertFalse(self.target.exists())
        self.assertFalse(self.reports[-1]['download_attempted'])
    def test_execute_requires_separate_approval(self):
        self.assertEqual(self.run_cli(['--execute','--url','https://example.org/']),2)
        self.assertEqual(self.reports[-1]['error_type'],'approval_required')
        self.factory.assert_not_called()
    def test_execute_requires_explicit_url(self):
        self.assertEqual(self.run_cli(['--execute','--approve-download']),2)
        self.assertEqual(self.reports[-1]['error_type'],'url_required')
    def test_invalid_url_not_echoed(self):
        self.run_cli(['--execute','--approve-download','--url','https://private:secret@example.org/'])
        self.assertEqual(self.reports[-1]['error_type'],'invalid_url')
        self.assertNotIn('secret',json.dumps(self.reports)); self.factory.assert_not_called()
    def test_unsafe_storage_blocks_even_with_all_options(self):
        self.run_cli(['--execute','--approve-download','--approve-create-directory','--url','https://example.org/'],lambda:{'safe':False})
        self.assertEqual(self.reports[-1]['error_type'],'unsafe_storage')
        self.assertFalse(self.target.exists()); self.factory.assert_not_called()
    def test_missing_directory_requires_own_approval(self):
        self.run_cli(['--execute','--approve-download','--url','https://example.org/'])
        self.assertEqual(self.reports[-1]['error_type'],'directory_creation_approval_required')
        self.assertFalse(self.target.exists()); self.factory.assert_not_called()
    def test_second_check_failure_blocks(self):
        self.target.mkdir()
        inspector=Mock(side_effect=[self.inspect(),{'safe':False}])
        self.run_cli(['--execute','--approve-download','--url','https://example.org/'],inspector)
        self.assertEqual(self.reports[-1]['error_type'],'unsafe_storage'); self.factory.assert_not_called()
    def test_fake_transport_cli_success_and_disablement(self):
        calls=[]; objects=[]
        class Transport:
            enabled=True
            def open(self,*args): calls.append(args); return Response()
        def factory(mode,**kwargs):
            self.assertEqual(mode,'real'); self.assertEqual(kwargs['policy'].max_redirects,0)
            fetcher=HTTPDocumentFetcher(resolver=lambda *a:['8.8.8.8'],transport=Transport(),**kwargs)
            objects.append(fetcher); return fetcher
        result=self.run_cli(['--execute','--approve-download','--approve-create-directory','--url','https://example.org/'],factory=factory)
        self.assertEqual(result,0); self.assertEqual(len(calls),1)
        report=self.reports[-1]
        self.assertEqual(report['http_status'],200)
        self.assertEqual(Path(report['storage_path']).read_bytes(),HTML)
        self.assertEqual(report['sha256'],hashlib.sha256(HTML).hexdigest())
        self.assertFalse(objects[0].enabled); self.assertFalse(objects[0].transport.enabled)
    def test_failure_no_retry_and_disabled(self):
        self.target.mkdir()
        class Transport:
            enabled=True
            def open(self,*args): raise TimeoutError('sensitive original error')
        obj=None
        def factory(mode,**kwargs):
            nonlocal obj
            obj=HTTPDocumentFetcher(resolver=lambda *a:['8.8.8.8'],transport=Transport(),**kwargs)
            return obj
        self.assertEqual(self.run_cli(['--execute','--approve-download','--url','https://example.org/'],factory=factory),1)
        self.assertEqual(self.reports[-1]['error_type'],'timeout')
        self.assertFalse(obj.enabled); self.assertFalse(obj.transport.enabled)
        self.assertNotIn('sensitive original error',json.dumps(self.reports))
    def test_inspection_exception_fails_closed(self):
        self.run_cli([],Mock(side_effect=OSError('private diagnostic')))
        self.assertEqual(self.reports[-1]['error_type'],'storage_inspection_failed')
        self.assertNotIn('private diagnostic',json.dumps(self.reports))
    def test_report_redacts_secret_if_reflected_in_inspection_reason(self):
        with patch.dict(os.environ,{'TAVILY_API_KEY':'fake-secret-never-print'}):
            self.run_cli([],lambda:{'safe':False,'reason':'fake-secret-never-print'})
        self.assertNotIn('fake-secret-never-print',json.dumps(self.reports))
    def test_subprocess_missing_approval_does_not_inspect_or_spawn_dns(self):
        project = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(project), PYTHONIOENCODING='ascii')
        result = subprocess.run(
            [sys.executable, '-B', 'fetch_once.py', '--execute', '--url', 'https://example.org/'],
            cwd=project, env=env, capture_output=True, encoding='utf-8',
        )
        self.assertEqual(result.returncode,2)
        report = json.loads(result.stdout)
        self.assertEqual(report['error_type'], 'approval_required')
        self.assertIn('사용자 승인', report['error_reason'])

class ACLTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.profile=Path(self.tmp.name)/'user'; self.local=self.profile/'AppData'/'Local'; self.local.mkdir(parents=True)
        self.target=self.local/'AIBlogAutomation'/'documents'
        self.sid='S-1-5-21-1-2-3-1001'
        self.info={'user':'HOST\\user','user_sid':self.sid,'group_sids':['S-1-5-11'],'profile':str(self.profile),
                   'local_appdata':str(self.local),'target':str(self.target),'target_exists':False,'nodes':[]}
        for p in (self.target,*self.target.parents):
            if p.exists(): self.info['nodes'].append({'path':str(p),'owner_sid':self.sid,'protected':False,'reparse':False,'dacl_present':True,
                'rules':[{'sid':self.sid,'rights':0x1f01ff,'allow':True,'inherited':True,'inherit_only':False,'inheritance_flags':'ContainerInherit, ObjectInherit'}]})
    def test_safe_missing_candidate_not_created(self):
        self.assertTrue(evaluate_storage(self.info)['safe']); self.assertFalse(self.target.exists())
    def test_broad_write_blocks_and_preserves_inheritance_report(self):
        self.info['nodes'][0]['rules'].append({'sid':'S-1-5-11','rights':197055,'allow':True,'inherited':True,'inherit_only':False,'inheritance_flags':'ContainerInherit, ObjectInherit'})
        report=evaluate_storage(self.info)
        self.assertFalse(report['safe']); self.assertIn('S-1-5-11',report['nodes'][0]['untrusted_write_sids'])
        self.assertTrue(report['nodes'][0]['rules'][-1]['inherited'])
    def test_unknown_owner_or_reparse_or_null_acl_blocks(self):
        for key,value in [('owner_sid','S-1-5-99'),('reparse',True),('dacl_present',False)]:
            with self.subTest(key=key):
                data=copy.deepcopy(self.info); data['nodes'][0][key]=value
                self.assertFalse(evaluate_storage(data)['safe'])
    def test_sandbox_user_and_wrong_location_block(self):
        data=copy.deepcopy(self.info); data['user']='HOST\\CodexSandboxOffline'
        self.assertFalse(evaluate_storage(data)['safe'])
        data=copy.deepcopy(self.info); data['target']=str(self.profile/'elsewhere')
        self.assertFalse(evaluate_storage(data)['safe'])
    def test_missing_or_malformed_acl_nodes_block(self):
        self.assertFalse(evaluate_storage({})['safe'])
        data=copy.deepcopy(self.info); data['nodes']=[]
        self.assertFalse(evaluate_storage(data)['safe'])
        data=copy.deepcopy(self.info); data['nodes'][0]['dacl_present']='yes'
        self.assertFalse(evaluate_storage(data)['safe'])
    def test_readonly_users_group_allowed(self):
        self.info['nodes'][0]['rules'].append({'sid':'S-1-5-32-545','rights':0x1200a9,'allow':True,'inherited':True,'inherit_only':False,'inheritance_flags':'ContainerInherit, ObjectInherit'})
        self.assertTrue(evaluate_storage(self.info)['safe'])

if __name__=='__main__': unittest.main()
