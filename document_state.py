"""작업·검색 실행별 원문 상태. 검색 정보·원문 메타데이터·검증·승인을 분리합니다."""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import re
import uuid
from zoneinfo import ZoneInfo

from document_fetcher import FetchedDocument, MockDocumentFetcher, FAILURE_STAGES, TLS_CATEGORIES
from search_types import SearchResult, from_legacy_mock
from fetch_policy import validate_url

STATES={'not_attempted','succeeded','failed','blocked'}
LABELS={'not_attempted':'미시도','succeeded':'원문 확보','failed':'수집 실패','blocked':'수집 불가·차단'}
DOCUMENT_FIELDS=('source_id','original_url','final_url','http_status','content_type','collected_at',
                 'access_status','method','sha256','storage_path','error_type','error_reason',
                 'failure_stage','tls_verify_code','tls_error_category')


def search_results(mock_rows,common_rows):
    results=[SearchResult.from_dict(row) for row in common_rows]
    for row in mock_rows:
        results.append(SearchResult.from_dict(row['search_result']) if 'search_result' in row else from_legacy_mock(row))
    # 동일 공급자/ID/URL의 중복 검색 항목이 위젯·상태 충돌을 만들지 않게 합니다.
    unique={}
    for source in results:
        unique.setdefault(source_key(source),source)
    return list(unique.values())


def source_key(source):
    source.to_dict()
    identity=[source.provider,source.source_id,source.url]
    return hashlib.sha256(json.dumps(identity,ensure_ascii=False).encode('utf-8')).hexdigest()


def new_book(sources,work_id,search_run_id=None):
    rows={}
    for source in sources:
        key=source_key(source)
        rows[key]={'source_id':source.source_id,'provider':source.provider,'url':source.url,
                   'state':'not_attempted','attempts':[]}
    return {'version':1,'work_id':work_id,'search_run_id':search_run_id or str(uuid.uuid4()),'results':rows}


def for_work(book,work_id):
    result=deepcopy(book);result['work_id']=work_id;return result


def evidence_revision(book):
    return hashlib.sha256(json.dumps(book,ensure_ascii=False,sort_keys=True).encode('utf-8')).hexdigest()


def evidence_status(book,approval_current=False):
    # 실제 원문 근거 검증기는 미구현입니다. Mock 재검증/사용자 승인/저장된 플래그로 승격하지 않습니다.
    return {'evidence_revision':evidence_revision(book),'evidence_review_required':True,
            'evidence_verification_status':'insufficient','publication_ready':False,
            'user_approval_current':bool(approval_current)}


def record_document(book,source,document):
    key=source_key(source)
    if key not in book['results']: raise ValueError('현재 검색 실행에 속하지 않는 자료입니다.')
    document.to_dict()
    if document.source_id!=source.source_id or document.original_url!=source.url:
        raise ValueError('수집 결과와 검색 자료 식별자가 다릅니다.')
    state={'not_fetched':'not_attempted','mock_fetched':'succeeded','fetched':'succeeded','failed':'failed','blocked':'blocked'}[document.access_status]
    result=deepcopy(book)
    metadata={field:getattr(document,field) for field in DOCUMENT_FIELDS}
    # 원문 바이트를 작업 JSON에 복제하지 않습니다. 실제 경로는 로드 때 자동으로 열지 않습니다.
    attempt={'attempt_id':str(uuid.uuid4()),'recorded_at':datetime.now(ZoneInfo('Asia/Seoul')).isoformat(),
             'document':metadata}
    result['results'][key]['state']=state
    result['results'][key]['attempts'].append(attempt)
    return result


def attempt_mock(book,source,fetcher=None):
    key=source_key(source)
    if key not in book['results']: raise ValueError('현재 검색 실행에 속하지 않는 자료입니다.')
    # UI 경로는 Mock 수집기만 사용합니다. 실제 공급자는 호출하지 않습니다.
    if source.provider!='mock' or source.metadata.get('mock') is not True:
        document=FetchedDocument(source.source_id,original_url=source.url,method='real',access_status='blocked',
            error_type='actual_collection_disabled',error_reason='실제 원문은 이 칸이 아니라 아래 "웹 원문 일괄 수집·등록"에서 수집합니다. 검색 요약은 원문을 대신하지 않습니다.')
    else:
        try:
            document=(fetcher or MockDocumentFetcher()).fetch(source)
            document.to_dict()
            if document.method!='mock':
                raise ValueError('Mock 수집 경로에 실제 수집 결과를 연결할 수 없습니다.')
            if document.source_id!=source.source_id or document.original_url!=source.url:
                raise ValueError('수집 자료 식별자 불일치')
        except Exception:
            document=FetchedDocument(source.source_id,original_url=source.url,method='mock',access_status='failed',
                error_type='collection_error',error_reason='이 자료의 수집에 실패했습니다. 다른 자료와 원고 편집은 계속할 수 있습니다.')
    return record_document(book,source,document)


def state_label(entry):
    label=LABELS[entry['state']]
    if entry['state']=='succeeded' and entry['attempts'][-1]['document']['method']=='mock':
        return 'Mock 원문 확보 (실제 원문 아님)'
    return label


def document_availability(entry):
    if not entry['attempts']: return 'unavailable'
    doc=entry['attempts'][-1]['document']
    if entry['state']!='succeeded': return 'unavailable'
    if doc['method']=='mock': return 'mock_fixture'
    # 저장된 경로는 신뢰하지 않으며 이 함수는 파일을 열거나 상태를 성공으로 재검증하지 않습니다.
    return 'unconfirmed_reference'


def validate_book(book,sources,work_id=None):
    def need(condition,field):
        if not condition: raise ValueError('원문 상태 '+field+': 구조·값 또는 작업/검색 식별자가 올바르지 않습니다.')
    need(type(book) is dict,'목록')
    need(set(book)=={'version','work_id','search_run_id','results'},'필드')
    need(type(book['version']) is int and book['version']==1,'version')
    for key in ('work_id','search_run_id'):
        need(type(book[key]) is str and bool(book[key]),key)
    if work_id is not None: need(book['work_id']==work_id,'work_id')
    need(type(book['results']) is dict,'results')
    expected={source_key(s):s for s in sources}
    need(set(book['results'])==set(expected),'자료 연결')
    for key,entry in book['results'].items():
        need(type(entry) is dict and set(entry)=={'source_id','provider','url','state','attempts'},'자료 필드')
        source=expected[key]
        need([entry['source_id'],entry['provider'],entry['url']]==[source.source_id,source.provider,source.url],'자료 식별자')
        need(type(entry['state']) is str and entry['state'] in STATES,'state')
        need(type(entry['attempts']) is list and len(entry['attempts'])<=1000,'attempts')
        for attempt in entry['attempts']:
            need(type(attempt) is dict and set(attempt)=={'attempt_id','recorded_at','document'},'시도 필드')
            for field in ('attempt_id','recorded_at'):
                need(type(attempt[field]) is str and bool(attempt[field]),field)
            try: moment=datetime.fromisoformat(attempt['recorded_at'])
            except ValueError: raise ValueError('원문 상태 기록 시각이 올바르지 않습니다.') from None
            need(moment.tzinfo is not None,'시각 시간대')
            doc=attempt['document']
            need(type(doc) is dict and set(doc)==set(DOCUMENT_FIELDS),'원문 메타데이터')
            need(doc['source_id']==source.source_id and doc['original_url']==source.url,'원문 식별자')
            need(doc['method'] in ('mock','real'),'수집 방식')
            need(doc['access_status'] in ('not_fetched','mock_fetched','fetched','failed','blocked'),'확보 상태')
            for field in ('final_url','content_type','collected_at','sha256','storage_path','error_type','error_reason','failure_stage','tls_error_category'):
                need(doc[field] is None or (type(doc[field]) is str and bool(doc[field])),field)
            need(doc['http_status'] is None or (type(doc['http_status']) is int and 100<=doc['http_status']<=599),'http_status')
            need(doc['tls_verify_code'] is None or (type(doc['tls_verify_code']) is int and doc['tls_verify_code']>=0),'tls_verify_code')
            need(doc['failure_stage'] is None or doc['failure_stage'] in FAILURE_STAGES,'failure_stage')
            need(doc['tls_error_category'] is None or doc['tls_error_category'] in TLS_CATEGORIES,'tls_error_category')
            success=doc['access_status'] in ('mock_fetched','fetched')
            if doc['collected_at'] is not None:
                try: collected=datetime.fromisoformat(doc['collected_at'])
                except ValueError: raise ValueError('원문 수집 시각이 올바르지 않습니다.') from None
                need(collected.tzinfo is not None,'수집 시각 시간대')
            if success:
                need((doc['access_status']=='mock_fetched')==(doc['method']=='mock'),'Mock 구분')
                need(doc['sha256'] is not None and re.fullmatch('[0-9a-f]{64}',doc['sha256']) is not None,'sha256')
                need(doc['content_type'] is not None and doc['collected_at'] is not None,'원문 정보')
                need(all(doc[f] is None for f in ('error_type','error_reason','failure_stage','tls_verify_code','tls_error_category')),'성공 오류 없음')
                if doc['final_url'] is not None: validate_url(doc['final_url'])
                if doc['method']=='real': need(doc['http_status']==200 and doc['final_url'] is not None and doc['storage_path'] is not None,'실제 원문 참조')
            else:
                need(doc['sha256'] is None and doc['storage_path'] is None,'미확보 원문 참조 없음')
                if doc['access_status'] in ('failed','blocked'): need(doc['error_type'] is not None and doc['error_reason'] is not None,'실패 사유')
        if not entry['attempts']: need(entry['state']=='not_attempted','미시도')
        else:
            access=entry['attempts'][-1]['document']['access_status']
            need(entry['state']=={'not_fetched':'not_attempted','mock_fetched':'succeeded','fetched':'succeeded','failed':'failed','blocked':'blocked'}[access],'최신 상태')
    return book
