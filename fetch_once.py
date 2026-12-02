"""1회 원문 수집 CLI. 기본은 읽기 전용 점검이며 자동 URL 선택/재시도 없음."""
import argparse
import json
import multiprocessing
import os
from pathlib import Path
import sys

from document_fetcher import get_document_fetcher
from fetch_policy import FetchPolicy, validate_url, FetchPolicyError
from search_types import SearchResult
from storage_safety import inspect_storage


def main(argv=None, *, inspector=None, fetcher_factory=None, output=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', help='사용자가 승인한 HTTP(S) URL. 생략 시 다운로드 불가')
    parser.add_argument('--execute',action='store_true',help='실제 다운로드 실행 모드')
    parser.add_argument('--approve-download',action='store_true',help='이 URL의 1회 다운로드에 대한 명시적 승인')
    parser.add_argument('--approve-create-directory',action='store_true',help='검증된 후보 폴더가 없을 때 생성 승인')
    args=parser.parse_args(argv)
    sink=output or (lambda value: print(json.dumps(value,ensure_ascii=False,indent=2)))
    def emit(value):
        # 환경변수는 출력하지 않습니다. 보고 대상 URL 등이 비밀 값을 반사해도 제거합니다.
        text=json.dumps(value,ensure_ascii=False)
        for name in ('TAVILY_API_KEY','OPENAI_API_KEY','GEMINI_API_KEY'):
            secret=os.environ.get(name)
            if secret: text=text.replace(secret,'[REDACTED]')
        sink(json.loads(text))
    inspect=inspector or inspect_storage
    factory=fetcher_factory or get_document_fetcher
    report={'mode':'execute' if args.execute else 'inspect','download_attempted':False,
            'http_status':None,'final_url':None,'storage_path':None,'sha256':None,
            'error_type':None,'error_reason':None,'fetcher_disabled_after':True,
            'failure_stage':None,'tls_verify_code':None,'tls_error_category':None,
            'limits':{'total_seconds':10,'connect_seconds':5,'read_seconds':5,'max_bytes':2097152,'max_redirects':0}}
    def stop(code,reason):
        report.update(error_type=code,error_reason=reason)
        emit(report); return 2
    if args.execute and not args.approve_download:
        return stop('approval_required','실제 요청에는 별도 사용자 승인과 --approve-download 옵션이 필요합니다.')
    if args.execute and not args.url:
        return stop('url_required','다운로드할 URL을 명시해야 합니다.')
    if args.url:
        try: validate_url(args.url)
        except FetchPolicyError:
            return stop('invalid_url','허용되지 않는 URL입니다. URL의 인증 정보 등 민감한 값은 출력하지 않습니다.')
    try:
        report['storage_check']=inspect()
        if type(report['storage_check']) is not dict:
            raise ValueError('invalid storage report')
    except Exception:
        return stop('storage_inspection_failed','저장 위치 조회가 실패했습니다. 생성·다운로드하지 않습니다.')
    check=report['storage_check']
    if not check.get('safe'):
        return stop('unsafe_storage','저장 위치 검증에 실패했습니다. 생성·수정·다운로드를 실행하지 않습니다.')
    if not args.execute:
        emit(report); return 0
    target=Path(check['target'])
    if not check['target_exists']:
        if not args.approve_create_directory:
            return stop('directory_creation_approval_required','저장 폴더가 없습니다. 생성 승인 없이는 다운로드하지 않습니다.')
        try:
            target.mkdir(parents=True,exist_ok=False)
        except OSError:
            return stop('directory_creation_failed','저장 폴더 생성에 실패했습니다. ACL을 자동 변경하지 않습니다.')
    # 생성/기존 경로 모두 실제 연결 직전에 다시 검사합니다.
    try:
        latest=inspect()
        if type(latest) is not dict: raise ValueError('invalid report')
    except Exception:
        return stop('storage_inspection_failed','실행 직전 저장 위치를 다시 확인할 수 없습니다.')
    if not latest.get('safe') or latest.get('target') != check['target'] or not latest.get('target_exists'):
        report['storage_check']=latest
        return stop('unsafe_storage','실행 직전 저장 위치 재검사에 실패했습니다. 다운로드하지 않습니다.')
    fetcher=None
    try:
        source=SearchResult('manual-once', '사용자 지정 원문', 'manual',url=args.url)
        fetcher=factory('real',enabled=True,policy=FetchPolicy(max_redirects=0),storage_root=target)
        report['download_attempted']=True
        document=fetcher.fetch(source)
        report.update(http_status=document.http_status,final_url=document.final_url,
                      storage_path=document.storage_path,sha256=document.sha256,
                      access_status=document.access_status,error_type=document.error_type,error_reason=document.error_reason)
        report.update(failure_stage=document.failure_stage,tls_verify_code=document.tls_verify_code,
                      tls_error_category=document.tls_error_category)
        result=0 if document.access_status=='fetched' else 1
    except Exception:
        report.update(error_type='execution_error',error_reason='실행 오류입니다. 비밀 값 노출을 막기 위해 원본 예외는 출력하지 않습니다.')
        result=1
    finally:
        if fetcher is not None:
            fetcher.enabled=False
            if hasattr(fetcher,'transport'): fetcher.transport.enabled=False
        report['fetcher_disabled_after']=fetcher is None or not fetcher.enabled
    emit(report)
    return result


if __name__ == '__main__':
    multiprocessing.freeze_support()
    sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
