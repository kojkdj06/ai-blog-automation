import copy
import hashlib
import unittest
from unittest.mock import patch
from document_fetcher import FetchedDocument, MockFixture, MockDocumentFetcher, get_document_fetcher, FetcherUnavailableError
from fetch_policy import FetchPolicy, FetchPolicyError, validate_url, authorize_destination
from search_types import SearchResult
from research import get_search_provider

HTML=b'<!doctype html><html><body>Mock original document.</body></html>'
PDF=b'%PDF-1.4\n% Mock fixture, not a parsed PDF document\n%%EOF'

class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.source=SearchResult('sample','Search title','test',url='https://example.org/doc',metadata={'summary':'SEARCH SUMMARY ONLY'})
        self.fetcher=MockDocumentFetcher({'sample':MockFixture(HTML,'text/html')})
    def test_mock_success_and_common_roundtrip(self):
        doc=self.fetcher.fetch(self.source)
        self.assertEqual(doc.access_status,'mock_fetched')
        self.assertEqual(doc.method,'mock')
        self.assertEqual(doc.original_url,self.source.url)
        self.assertEqual(doc.content_bytes(),HTML)
        self.assertEqual(FetchedDocument.from_dict(doc.to_dict()),doc)
        self.assertIsNone(doc.http_status); self.assertIsNone(doc.final_url)
    def test_summary_never_becomes_original_or_verified(self):
        before=copy.deepcopy(self.source.to_dict())
        doc=self.fetcher.fetch(self.source)
        self.assertNotIn(b'SEARCH SUMMARY',doc.content_bytes())
        self.assertEqual(before,self.source.to_dict())
        self.assertEqual(self.source.evidence,[])
        self.assertEqual(self.source.original_access_status,'unknown')
        self.assertNotIn('verified',doc.to_dict().values())
        missing=MockDocumentFetcher({}).fetch(self.source)
        self.assertEqual(missing.access_status,'failed'); self.assertIsNone(missing.content_base64)
    def test_hash_matches_original_bytes_and_rejects_tamper(self):
        doc=self.fetcher.fetch(self.source)
        self.assertEqual(doc.sha256,hashlib.sha256(HTML).hexdigest())
        data=doc.to_dict(); data['sha256']='0'*64
        with self.assertRaises(ValueError): FetchedDocument.from_dict(data)
    def test_unknown_values_and_mock_source_without_url(self):
        doc=FetchedDocument('id')
        for key in ('original_url','final_url','http_status','content_type','collected_at','content_base64','sha256','error_type','error_reason'):
            self.assertIsNone(doc.to_dict()[key])
        source=get_search_provider().search('topic','최신 공식 자료')[0]
        doc=get_document_fetcher().fetch(source)
        self.assertEqual(doc.access_status,'mock_fetched'); self.assertIsNone(doc.original_url)
    def test_failure_states_do_not_claim_success(self):
        cases=[(MockFixture(error_type='timeout',error_reason='Mock timeout'),'timeout'),
               (MockFixture(HTML,'text/html',http_status=404),'http_error'),
               (MockFixture(None,'text/html'),'invalid_body')]
        for fixture,code in cases:
            with self.subTest(code=code):
                doc=MockDocumentFetcher({'sample':fixture}).fetch(self.source)
                self.assertEqual(doc.access_status,'failed'); self.assertEqual(doc.error_type,code)
                self.assertIsNone(doc.sha256); self.assertIsNone(doc.content_base64)
        self.assertEqual(MockDocumentFetcher({'sample':cases[1][0]}).fetch(self.source).http_status,404)
    def test_invalid_document_structures(self):
        for data in ([],{}, {'source_id':'x','http_status':True}, {'source_id':'x','access_status':'failed'},
                     {'source_id':'x','access_status':'fetched','method':'mock'},
                     {'source_id':'x','content_base64':'bad'}, {'source_id':'x','collected_at':'yesterday'}):
            with self.subTest(data=data),self.assertRaises(ValueError): FetchedDocument.from_dict(data)
        doc=self.fetcher.fetch(self.source).to_dict()
        doc['access_status']='fetched'
        with self.assertRaises(ValueError): FetchedDocument.from_dict(doc)
    def test_real_fetcher_unavailable_without_network(self):
        with patch('socket.getaddrinfo',side_effect=AssertionError('DNS forbidden')),patch('urllib.request.OpenerDirector.open',side_effect=AssertionError('HTTP forbidden')):
            with self.assertRaises(FetcherUnavailableError): get_document_fetcher('real')
            with self.assertRaises(FetcherUnavailableError): get_document_fetcher('unknown')
            self.assertEqual(self.fetcher.fetch(self.source).method,'mock')
    def test_pdf_and_html_distinct_without_parsing(self):
        policy=FetchPolicy()
        self.assertEqual(policy.check_response('text/html; charset=utf-8',HTML,0),'html')
        self.assertEqual(policy.check_response('application/pdf',PDF,0),'pdf')
        doc=MockDocumentFetcher({'sample':MockFixture(PDF,'application/pdf')}).fetch(self.source)
        self.assertEqual(doc.content_bytes(),PDF)
        with self.assertRaises(FetchPolicyError): policy.check_response('text/html',PDF,0)
        with self.assertRaises(FetchPolicyError): policy.check_response('application/pdf',HTML,0)
    def test_size_and_time_limits_return_failure(self):
        for policy,fixture,code in [(FetchPolicy(max_bytes=10),MockFixture(HTML,'text/html'),'size_limit'),
                                    (FetchPolicy(timeout_seconds=1),MockFixture(HTML,'text/html',elapsed_seconds=2),'timeout')]:
            doc=MockDocumentFetcher({'sample':fixture},policy).fetch(self.source)
            self.assertEqual(doc.access_status,'failed'); self.assertEqual(doc.error_type,code)
            self.assertIsNone(doc.sha256)
    def test_invalid_url_is_blocked_by_fetcher(self):
        self.source.url='http://127.0.0.1/doc'
        doc=self.fetcher.fetch(self.source)
        self.assertEqual(doc.access_status,'blocked'); self.assertIsNone(doc.content_base64)

class FetchSecurityTests(unittest.TestCase):
    def test_invalid_urls_and_credentials(self):
        for url in ('file:///etc/passwd','ftp://example.org/doc','javascript:alert(1)','//example.org/doc',
                    'https://name:pass@example.org/','https://example.org:22/','https://example.org/\n',
                    'https://example.org\\@127.0.0.1/','http://%31%32%37.0.0.1/', 'http://2130706433/',
                    'http://127.1/','http://0177.0.0.1/','http://0x7f000001/'):
            with self.subTest(url=url),self.assertRaises(FetchPolicyError): validate_url(url)
    def test_internal_ipv4_ipv6_and_metadata_denied(self):
        for host in ('localhost','LOCALHOST.','x.localhost','metadata.google.internal','instance-data',
                     '10.0.0.1','127.0.0.1','192.168.1.1','172.16.0.1','169.254.169.254','100.100.100.200',
                     '0.0.0.0','224.0.0.1','168.63.129.16','[64:ff9b::7f00:1]','[2002:7f00:1::]',
                     '[::1]','[::]','[fd00::1]','[fe80::1]',
                     '[::ffff:127.0.0.1]','[fe80::1%25eth0]'):
            with self.subTest(host=host),self.assertRaises(FetchPolicyError): validate_url('http://'+host+'/')
    def test_dns_requires_all_public_addresses_no_resolution(self):
        with patch('socket.getaddrinfo',side_effect=AssertionError('DNS forbidden')):
            self.assertEqual(validate_url('https://example.org/'),'https://example.org/')
            with self.assertRaises(FetchPolicyError): authorize_destination('https://example.org/')
            with self.assertRaises(FetchPolicyError): authorize_destination('https://example.org/',['8.8.8.8','10.0.0.1'])
            self.assertEqual(authorize_destination('https://example.org/',['8.8.8.8']),('8.8.8.8',))
            self.assertEqual(authorize_destination('https://8.8.8.8/'),('8.8.8.8',))
    def test_every_redirect_target_revalidated(self):
        policy=FetchPolicy(max_redirects=2)
        initial='https://example.org/start'
        authorize_destination(initial,['8.8.8.8'])
        next_url=policy.redirect(initial,'/next',['8.8.8.8'],hop=1)
        self.assertEqual(next_url,'https://example.org/next')
        for target,ips,hop in [('http://169.254.169.254/',None,2),('http://localhost/',None,2),
                               ('//other.example.org/',['192.168.1.1'],2),('https://other.example.org/',None,2),
                               ('/ok',['8.8.8.8'],3),('file:///secret',None,2),('\n/ok',None,2)]:
            with self.subTest(target=target),self.assertRaises(FetchPolicyError): policy.redirect(next_url,target,ips,hop=hop)
    def test_policy_config_and_unsupported_content(self):
        for kw in ({'max_bytes':0},{'timeout_seconds':float('nan')},{'max_redirects':True}):
            with self.assertRaises(ValueError): FetchPolicy(**kw)
        for mime in (None,'text/plain','application/octet-stream'):
            with self.assertRaises(FetchPolicyError): FetchPolicy().check_response(mime,HTML,0)

if __name__=='__main__': unittest.main()
