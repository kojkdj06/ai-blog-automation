import gzip
import hashlib
import io
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from document_fetcher import get_document_fetcher, FetcherUnavailableError
from fetch_policy import FetchPolicy, FetchPolicyError
from http_fetcher import HTTPDocumentFetcher, DocumentStore
from http_transport import PinnedHTTPTransport, PinnedResponse, resolve_bounded
from search_types import SearchResult

HTML=b'<!doctype html><html><body>Original bytes</body></html>'

class FakeResponse:
    def __init__(self, chunks=None, headers=None, status=200, peer='8.8.8.8', before_read=None):
        self.chunks=list(chunks if chunks is not None else [HTML])
        self.headers=headers if headers is not None else {'content-type':'text/html'}
        self.status=status; self.peer_ip=peer; self.closed=False; self.before_read=before_read
    def read(self,size):
        if self.before_read: self.before_read()
        if not self.chunks: return b''
        chunk=self.chunks.pop(0)
        if isinstance(chunk,Exception): raise chunk
        if len(chunk)>size:
            self.chunks.insert(0,chunk[size:]); return chunk[:size]
        return chunk
    def close(self): self.closed=True

class FakeTransport:
    def __init__(self,*responses): self.responses=list(responses); self.calls=[]
    def open(self,*args):
        self.calls.append(args)
        response=self.responses.pop(0)
        if isinstance(response,Exception): raise response
        return response

class HTTPFetcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'documents'
        self.source=SearchResult('source','title','test',url='https://example.org/doc',metadata={'summary':'not original'})
    def fetcher(self,transport,resolver=None,**kwargs):
        return HTTPDocumentFetcher(enabled=True,transport=transport,resolver=resolver or (lambda *a:['8.8.8.8']),storage_root=self.root,**kwargs)
    def assert_failed(self,result,code):
        self.assertNotEqual(result.access_status,'fetched'); self.assertEqual(result.error_type,code)
        self.assertIsNone(result.content_base64); self.assertIsNone(result.sha256)
        self.assertFalse(self.root.exists() and list(self.root.iterdir()))
    def test_success_separate_atomic_storage_and_source_unchanged(self):
        before=self.source.to_dict()
        response=FakeResponse(headers={'content-type':'text/html','content-length':str(len(HTML))})
        result=self.fetcher(FakeTransport(response)).fetch(self.source)
        self.assertEqual(result.access_status,'fetched'); self.assertTrue(response.closed)
        self.assertEqual(Path(result.storage_path).read_bytes(),HTML)
        self.assertEqual(result.sha256,hashlib.sha256(HTML).hexdigest())
        self.assertEqual(self.source.to_dict(),before)
        self.assertEqual(self.source.evidence,[])
        self.assertEqual(Path(result.storage_path).suffix,'.bin')
    def test_disabled_has_no_dns_or_transport(self):
        resolver=Mock(side_effect=AssertionError('DNS'))
        result=HTTPDocumentFetcher(resolver=resolver).fetch(self.source)
        self.assertEqual(result.error_type,'disabled'); resolver.assert_not_called()
        with self.assertRaises(FetcherUnavailableError): get_document_fetcher('real')
        self.assertEqual(get_document_fetcher().__class__.__name__,'MockDocumentFetcher')
    def test_mixed_dns_internal_rejected_before_connect(self):
        transport=FakeTransport()
        result=self.fetcher(transport,lambda *a:['8.8.8.8','127.0.0.1']).fetch(self.source)
        self.assert_failed(result,'blocked_address'); self.assertEqual(transport.calls,[])
    def test_dns_pinned_once_peer_mismatch_rejected(self):
        resolver=Mock(side_effect=[['8.8.8.8'],['127.0.0.1']])
        transport=FakeTransport(FakeResponse(peer='127.0.0.1'))
        self.assert_failed(self.fetcher(transport,resolver).fetch(self.source),'peer_mismatch')
        self.assertEqual(resolver.call_count,1)
        self.assertEqual(transport.calls[0][1],'8.8.8.8')
    def test_redirect_internal_and_rebinding_rejected(self):
        for location in ('http://127.0.0.1/','https://example.org/next'):
            with self.subTest(location=location):
                transport=FakeTransport(FakeResponse(status=302,headers={'location':location}))
                resolver=Mock(side_effect=[['8.8.8.8'],['10.0.0.1']])
                result=self.fetcher(transport,resolver).fetch(self.source)
                self.assert_failed(result,'blocked_address'); self.assertEqual(len(transport.calls),1)
    def test_public_redirect_rechecks_dns_and_peer(self):
        resolver=Mock(side_effect=[['8.8.8.8'],['1.1.1.1']])
        first=FakeResponse(status=302,headers={'location':'https://other.example.org/doc'})
        transport=FakeTransport(first,FakeResponse(peer='1.1.1.1'))
        result=self.fetcher(transport,resolver).fetch(self.source)
        self.assertEqual(result.access_status,'fetched'); self.assertEqual(resolver.call_count,2)
        self.assertEqual(result.final_url,'https://other.example.org/doc'); self.assertTrue(first.closed)
        self.assertEqual(transport.calls[1][1],'1.1.1.1')
    def test_tls_validation_failure(self):
        self.assert_failed(self.fetcher(FakeTransport(ssl.SSLCertVerificationError('untrusted'))).fetch(self.source),'tls_validation_failed')
    def test_wire_size_exceeded_without_length(self):
        result=self.fetcher(FakeTransport(FakeResponse([b'x'*110])),policy=FetchPolicy(max_bytes=100)).fetch(self.source)
        self.assert_failed(result,'size_limit')
    def test_decompressed_size_exceeded(self):
        body=gzip.compress(b'<!doctype html>'+b'x'*10000)
        response=FakeResponse([body],headers={'content-type':'text/html','content-encoding':'gzip'})
        result=self.fetcher(FakeTransport(response),policy=FetchPolicy(max_bytes=200)).fetch(self.source)
        self.assertIn(result.error_type,('decompressed_limit','size_limit')); self.assertNotEqual(result.access_status,'fetched')
    def test_gzip_success_and_truncated_stream(self):
        body=gzip.compress(HTML)
        headers={'content-type':'text/html','content-encoding':'gzip'}
        result=self.fetcher(FakeTransport(FakeResponse([body],headers))).fetch(self.source)
        self.assertEqual(result.content_bytes(),HTML)
        Path(result.storage_path).unlink()
        result=self.fetcher(FakeTransport(FakeResponse([body[:-4]],headers))).fetch(self.source)
        self.assert_failed(result,'incomplete_download')
    def test_total_timeout_during_read(self):
        now=[0.0]
        response=FakeResponse(before_read=lambda:now.__setitem__(0,11))
        result=self.fetcher(FakeTransport(response),clock=lambda:now[0]).fetch(self.source)
        self.assert_failed(result,'timeout'); self.assertTrue(response.closed)
    def test_total_timeout_during_dns(self):
        now=[0.0]
        def resolver(*args): now[0]=11; return ['8.8.8.8']
        transport=FakeTransport()
        self.assert_failed(self.fetcher(transport,resolver,clock=lambda:now[0]).fetch(self.source),'timeout')
        self.assertEqual(transport.calls,[])
    def test_midstream_failure_and_content_length_truncation(self):
        for response,code in [(FakeResponse([HTML[:10],OSError('broken')]),'download_failed'),
                              (FakeResponse(headers={'content-type':'text/html','content-length':'100'}),'incomplete_download')]:
            with self.subTest(code=code): self.assert_failed(self.fetcher(FakeTransport(response)).fetch(self.source),code)
    def test_connect_and_read_timeout(self):
        for transport in (FakeTransport(TimeoutError('connect timeout')),
                          FakeTransport(FakeResponse([TimeoutError('read timeout')]))):
            with self.subTest(transport=transport):
                self.assert_failed(self.fetcher(transport).fetch(self.source),'timeout')
    def test_save_completes_after_deadline_removes_published_file(self):
        now=[0.0]
        fetcher=self.fetcher(FakeTransport(FakeResponse()),clock=lambda:now[0])
        save=fetcher.store.save
        def slow_save(body):
            path=save(body); now[0]=11; return path
        with patch.object(fetcher.store,'save',side_effect=slow_save):
            self.assert_failed(fetcher.fetch(self.source),'timeout')
    def test_non200_partial_and_type_mismatch(self):
        for response,code in [(FakeResponse(status=404),'http_error'),(FakeResponse(status=206),'http_error'),
                              (FakeResponse([b'%PDF-1.4'],{'content-type':'text/html'}),'unsupported_content'),
                              (FakeResponse(headers={'content-type':'text/plain'}),'unsupported_content')]:
            with self.subTest(code=code): self.assert_failed(self.fetcher(FakeTransport(response)).fetch(self.source),code)
    def test_storage_fsync_and_publish_failure_cleanup(self):
        for name in ('http_fetcher.os.fsync','http_fetcher.os.link'):
            with self.subTest(name=name),patch(name,side_effect=OSError('disk failure')):
                self.assert_failed(self.fetcher(FakeTransport(FakeResponse())).fetch(self.source),'storage_error')
    def test_existing_content_preserved_on_collision(self):
        self.root.mkdir(); existing=self.root/'fixed.bin'; existing.write_bytes(b'keep')
        with patch('http_fetcher.uuid.uuid4') as value:
            value.return_value.hex='fixed'
            with self.assertRaises(FileExistsError): DocumentStore(self.root).save(HTML)
        self.assertEqual(existing.read_bytes(),b'keep')
        self.assertEqual(list(self.root.iterdir()),[existing])
    def test_ambiguous_framing_and_compression_rejected(self):
        for headers in ({'content-type':'text/html','content-length':'50','transfer-encoding':'chunked'},
                        {'content-type':'text/html','content-encoding':'br'}):
            result=self.fetcher(FakeTransport(FakeResponse(headers=headers))).fetch(self.source)
            self.assertNotEqual(result.access_status,'fetched')
    def test_dns_timeout_raises_without_waiting_for_lookup(self):
        import threading
        release=threading.Event()
        def slow(*args,**kwargs):
            release.wait(5); return []
        try:
            with patch('http_transport.socket.getaddrinfo',side_effect=slow):
                started=time.monotonic()
                with self.assertRaises(TimeoutError): resolve_bounded('example.org',443,time.monotonic()+0.2)
                self.assertLess(time.monotonic()-started,2)
        finally: release.set()
    def test_dns_failure_is_dns_failed(self):
        for side in ({'side_effect':OSError('denied')},{'return_value':[]}):
            with self.subTest(side=side),patch('http_transport.socket.getaddrinfo',**side):
                with self.assertRaises(FetchPolicyError) as raised: resolve_bounded('example.org',443,time.monotonic()+5)
                self.assertEqual(raised.exception.code,'dns_failed')
    def test_dns_success_dedupes_addresses(self):
        rows=[(2,1,6,'',('8.8.8.8',443)),(2,1,6,'',('8.8.8.8',443)),(2,1,6,'',('1.1.1.1',443))]
        with patch('http_transport.socket.getaddrinfo',return_value=rows):
            self.assertEqual(resolve_bounded('example.org',443,time.monotonic()+5),['8.8.8.8','1.1.1.1'])
    def run_stdin_bootstrap(self, public_https, host, port):
        # 런처처럼 python -I - 로 실행하고 network_guard를 먼저 설치합니다. 외부 접속은 하지 않습니다.
        code=("import sys,time"+chr(10)+"sys.path.insert(0,sys.argv[1])"+chr(10)+
              "import network_guard"+chr(10)+"network_guard.install(public_https=sys.argv[2]=='1')"+chr(10)+
              "from http_transport import resolve_bounded"+chr(10)+
              "from fetch_policy import FetchPolicyError"+chr(10)+
              "try:"+chr(10)+" print('OK',resolve_bounded(sys.argv[3],int(sys.argv[4]),time.monotonic()+15))"+chr(10)+
              "except FetchPolicyError as e:"+chr(10)+" print('ERR',e.code)"+chr(10))
        root=str(Path(__file__).resolve().parents[1])
        done=subprocess.run([sys.executable,'-I','-B','-',root,'1' if public_https else '0',host,str(port)],
            input=code,capture_output=True,text=True,timeout=40)
        self.assertEqual(done.returncode,0,done.stderr)
        return done.stdout.strip()
    def test_dns_works_from_stdin_bootstrap_via_guard(self):
        self.assertIn('127.0.0.1',self.run_stdin_bootstrap(True,'localhost',443))
    def test_dns_blocked_offline_and_port_80_without_real_lookup(self):
        self.assertEqual(self.run_stdin_bootstrap(False,'example.org',443),'ERR dns_failed')
        self.assertEqual(self.run_stdin_bootstrap(True,'example.org',80),'ERR dns_failed')
    def test_duplicate_set_cookie_allowed_other_duplicates_rejected(self):
        resp=Mock(); resp.status=200; sock=Mock(); sock.getpeername.return_value=('8.8.8.8',443)
        resp.getheaders.return_value=[('Content-Type','text/html'),('Set-Cookie','a=1'),('set-cookie','b=2')]
        headers=PinnedResponse(resp,sock,Mock(),time.monotonic()+5,2,time.monotonic).headers
        self.assertEqual(headers['content-type'],'text/html'); self.assertEqual(headers['set-cookie'],'a=1')
        for name in ('Content-Length','Location','Content-Type'):
            resp.getheaders.return_value=[(name,'1'),(name.lower(),'2')]
            with self.subTest(name=name),self.assertRaises(FetchPolicyError) as raised:
                PinnedResponse(resp,sock,Mock(),time.monotonic()+5,2,time.monotonic)
            self.assertEqual(raised.exception.code,'duplicate_header')

class TransportTests(unittest.TestCase):
    def test_default_tls_context_requires_certificate_and_hostname(self):
        context=ssl.create_default_context()
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode,ssl.CERT_REQUIRED)
    def test_socket_is_numeric_tls_uses_original_host_and_no_secrets(self):
        sock=Mock(); sock.getpeername.return_value=('8.8.8.8',443)
        response=Mock(); response.status=200; response.getheaders.return_value=[('Content-Type','text/html')]
        context=Mock(); context.wrap_socket.return_value=sock
        with patch('http_transport.socket.socket',return_value=sock), patch('http_transport.ssl.create_default_context',return_value=context), patch('http_transport.http.client.HTTPResponse',return_value=response), patch('http_transport.threading.Timer') as timer:
            result=PinnedHTTPTransport(enabled=True).open('https://example.org/doc','8.8.8.8',time.monotonic()+5,2,2)
            sock.connect.assert_called_once_with(('8.8.8.8',443))
            context.wrap_socket.assert_called_once_with(sock,server_hostname='example.org',do_handshake_on_connect=False)
            sock.do_handshake.assert_called_once()
            message=sock.sendall.call_args.args[0]
            self.assertIn(b'Host: example.org',message); self.assertNotIn(b'Authorization',message); self.assertNotIn(b'Cookie',message)
            result.close(); timer.return_value.cancel.assert_called()
    def test_tls_failure_closes_socket_before_request(self):
        sock=Mock(); sock.getpeername.return_value=('8.8.8.8',443)
        sock.do_handshake.side_effect=ssl.SSLCertVerificationError('bad certificate')
        context=Mock(); context.wrap_socket.return_value=sock
        with patch('http_transport.socket.socket',return_value=sock),patch('http_transport.ssl.create_default_context',return_value=context),patch('http_transport.threading.Timer'):
            with self.assertRaises(ssl.SSLCertVerificationError):
                PinnedHTTPTransport(enabled=True).open('https://example.org/','8.8.8.8',time.monotonic()+5,2,2)
        sock.close.assert_called(); sock.sendall.assert_not_called()
    def test_real_transport_disabled_before_socket(self):
        with patch('http_transport.socket.socket',side_effect=AssertionError('network')):
            with self.assertRaises(ValueError): PinnedHTTPTransport().open('https://example.org/','8.8.8.8',time.monotonic()+5,2,2)
    def test_deadline_watchdog_closes_active_tls_socket(self):
        raw=Mock(); raw.getpeername.return_value=('8.8.8.8',443)
        tls=Mock(); tls.getpeername.return_value=('8.8.8.8',443)
        context=Mock(); context.wrap_socket.return_value=tls
        response=Mock(); response.status=200; response.getheaders.return_value=[]
        with patch('http_transport.socket.socket',return_value=raw),patch('http_transport.ssl.create_default_context',return_value=context),patch('http_transport.http.client.HTTPResponse',return_value=response),patch('http_transport.threading.Timer') as timer:
            result=PinnedHTTPTransport(enabled=True).open('https://example.org/','8.8.8.8',time.monotonic()+5,2,2)
            callback=timer.call_args.args[1]
            callback()
            tls.shutdown.assert_called_once(); tls.close.assert_called()
            raw.shutdown.assert_not_called()
            result.close()

if __name__=='__main__': unittest.main()
