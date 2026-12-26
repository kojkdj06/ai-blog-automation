"""JSON 검증과 원자적 기록. 기존 파일은 저장(직접 또는 work_autosave의 자동 저장) 때만 변경합니다."""
from contextlib import contextmanager
import hashlib
import json
import os
import tempfile
from pathlib import Path
from search_types import SearchResult, to_legacy_mock
from document_state import validate_book, search_results, evidence_revision
from manual_sources import validate_sources as validate_manual_sources, revision as manual_revision
from evidence_candidates import validate_book as validate_candidates
from draft_revisions import validate_history
from semantic_records import validate_records
from review_scope_records import HISTORY as SCOPE_HISTORY, validate_scope_history
from work_topic import REVIEW, MATERIALS, item_key


MAX_WORK_BYTES = 16 * 1024 * 1024
AI_REVIEW_RECORDS = 'ai_review_records'


class WorkFileChanged(ValueError):
    """The file is no longer the one this session read or wrote. Nothing was written."""


def _read_bytes(path, max_bytes):
    with path.open('rb') as file:
        if os.fstat(file.fileno()).st_size > max_bytes:
            raise ValueError('작업 파일 크기 제한을 초과했습니다.')
        raw = file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError('작업 파일 크기 제한을 초과했습니다.')
    return raw


def unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON에 중복 키가 있습니다.')
        result[key] = value
    return result


def reject_json_constant(_):
    raise ValueError('JSON 숫자 값이 올바르지 않습니다.')


def _decode_work(raw):
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_json_object,
                          parse_constant=reject_json_constant)
    except (UnicodeError, RecursionError, json.JSONDecodeError):
        raise ValueError('작업 JSON 형식 또는 중첩이 올바르지 않습니다.') from None
    return validate_work(data)


def read_work_json(path, *, max_bytes=MAX_WORK_BYTES):
    return _decode_work(_read_bytes(path, max_bytes))


def read_work_snapshot(path):
    raw = _read_bytes(path, MAX_WORK_BYTES)
    return _decode_work(raw), hashlib.sha256(raw).hexdigest()


def digest(path, *, expected=None):
    raw = _read_bytes(path, MAX_WORK_BYTES)
    if expected is not None and _decode_work(raw) != expected:
        raise ValueError('디스크에 기록된 작업이 저장한 내용과 다릅니다.')
    return hashlib.sha256(raw).hexdigest()


@contextmanager
def _work_write_lock(path):
    # Keep the sidecar so all sessions lock the same file even after JSON replacement.
    lock_path = path.with_name(path.name + '.lock')
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(lock_path, flags, 0o600), 'r+b', buffering=0) as lock:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield
        # The OS releases the lock on descriptor close, including process exit.


@contextmanager
def _new_work_lock(path):
    # Windows rename refuses to replace a destination. On POSIX, serialize
    # the existence check and rename without leaving a file on failed saves.
    if os.name == 'nt':
        yield
        return
    import fcntl
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        yield
    finally:
        os.close(directory)


def _keep_copy(path, copy_path, expected_digest):
    raw = _read_bytes(path, MAX_WORK_BYTES)
    if hashlib.sha256(raw).hexdigest() != expected_digest:
        raise WorkFileChanged('외부 파일 변경 감지: 사본을 남기는 동안 저장 파일의 내용이 변경되었습니다.')
    copy_path.parent.mkdir(parents=True, exist_ok=True)
    temp = copy_path.with_suffix('.tmp')
    try:
        with temp.open('xb') as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        # Same rule as a new work file: an existing copy is never replaced.
        with _new_work_lock(copy_path):
            if copy_path.exists():
                raise FileExistsError('같은 이름의 사본이 이미 있습니다.')
            os.rename(temp, copy_path)
    finally:
        if temp.exists():
            temp.unlink()


def replace_work(path, data, expected_digest, *, copy_path=None, before_commit=None):
    """copy_path: first keep the current file there. If that fails, the file is not replaced."""
    with _work_write_lock(path):
        if digest(path) != expected_digest:
            raise WorkFileChanged('외부 파일 변경 감지: 불러온 뒤 저장 파일의 내용이 변경되었습니다. '
                                  '현재 편집 내용을 새 작업으로 저장하거나 파일을 다시 불러와 주세요.')
        if copy_path is not None:
            _keep_copy(path, copy_path, expected_digest)
        atomic_write(path, data, before_commit=before_commit)


def validate_work(data):
    def require(ok, path):
        if not ok:
            raise ValueError(f'{path}: 항목이 없거나 자료형·값이 올바르지 않습니다.')
    def typed(obj, key, typ, path, optional=False):
        if optional and key not in obj:
            return
        require(key in obj and type(obj[key]) is typ, path + '.' + key)
    require(type(data) is dict, '작업')
    for k in ('블로그 주제', '참고자료', '저장한 날짜와 시간'):
        typed(data, k, str, '작업')
    typed(data, '원고', str, '작업', True)
    typed(data, 'work_id', str, '작업', True)
    meta = data.get('v0.2', {})
    require(type(meta) is dict, 'v0.2')
    if AI_REVIEW_RECORDS in meta:
        require(type(meta[AI_REVIEW_RECORDS]) is dict, 'AI 검토 기록 묶음')
        validate_records(meta[AI_REVIEW_RECORDS])
    if SCOPE_HISTORY in meta:
        validate_scope_history(meta[SCOPE_HISTORY])
    validate_history(meta.get('draft_revision_history', []))
    manual = validate_manual_sources(meta.get('manual_sources', []))
    if 'manual_sources_revision' in meta:
        require(meta['manual_sources_revision'] == manual_revision(manual), '사용자 제공 자료 버전')
    typed(meta, 'manual_checked_revision', str, 'v0.2', True)
    if meta.get('evidence_candidates') is not None:
        validate_candidates(meta['evidence_candidates'], data.get('원고', ''), manual,
                            meta.get('draft_title', ''))
    for key in ('evidence_review_required','publication_ready'):
        typed(meta,key,bool,'v0.2',True)
    if 'evidence_verification_status' in meta:
        require(meta['evidence_verification_status']=='insufficient','실제 원문 검증기는 아직 미구현입니다')
    if 'evidence_review_required' in meta:
        require(meta['evidence_review_required'] is True,'근거 재검토 필요')
    if 'publication_ready' in meta:
        require(meta['publication_ready'] is False,'검증 미완료 자료의 게시 차단')
    def tavily_results(rows):
        require(type(rows) is list, 'common_search_results')
        for result in rows:
            common = SearchResult.from_dict(result)
            require(common.provider == 'tavily' and common.original_access_status == 'not_fetched'
                    and not common.evidence, 'Tavily 검색 결과는 원문 미확보 상태여야 합니다.')
    common_results = meta.get('common_search_results', [])
    tavily_results(common_results)
    for k, t in {'schema_version':str, 'mock':bool, 'approval':bool, 'revalidation_needed':bool,
                 'draft_title':str, 'draft_body':str, 'draft_version':str, 'approved_version':str}.items():
        typed(meta, k, t, 'v0.2', True)
    if 'schema_version' in meta:
        require(meta['schema_version'] in ('0.2', '0.2.2'), 'v0.2.schema_version')
    def sources(rows):
        require(type(rows) is list, '검색 자료 목록')
        for s in rows:
            require(type(s) is dict, '검색 자료')
            if 'search_result' in s:
                common = SearchResult.from_dict(s['search_result'])
                require(to_legacy_mock(common) == s, '검색 자료와 공통 검색 결과 일치 여부')
            for k in ('id','title','source','source_type','published_at','identifier','applicable_year','policy','conditions','searched_at','topic'):
                typed(s,k,str,'검색 자료')
            for k in ('original','mock'):
                typed(s,k,bool,'검색 자료')
            require(type(s.get('claims')) is dict, '검색 자료.claims')
            for k,v in s['claims'].items():
                if k == 'age':
                    require(type(v) is list and len(v)==2 and all(type(n) is int for n in v), 'claims.age')
                elif k == 'amount':
                    require(type(v) is int and v >= 0, 'claims.amount')
                elif k in ('income','conditional','documents','online'):
                    require(type(v) is bool, 'claims.'+k)
                elif k == 'eligibility':
                    require(type(v) is str, 'claims.eligibility')
                else:
                    require(False, '지원하지 않는 claims.'+k)
    sources(meta.get('sources', []))
    if 'document_states' in meta:
        validate_book(meta['document_states'],search_results(meta.get('sources',[]),common_results),data.get('work_id'))
        if 'evidence_revision' in meta:
            require(meta['evidence_revision']==evidence_revision(meta['document_states']),'근거 상태 버전')
    for key in ('verification','improvements'):
        rows=meta.get(key,[])
        require(type(rows) is list, key)
        for r in rows:
            require(type(r) is dict, key)
            for k in ('claim','status','reason','error_type'):
                typed(r,k,str,key)
            require(r['status'] in ('verified','review_needed','insufficient'), key+'.status')
            require(type(r.get('source_ids')) is list and all(type(i) is str for i in r['source_ids']), key+'.source_ids')
    rows=meta.get('source_evaluations',[])
    require(type(rows) is list, 'source_evaluations')
    for r in rows:
        require(type(r) is dict, 'source_evaluations')
        for k,t in [('source_id',str),('priority',int),('reason',str)]:
            typed(r,k,t,'source_evaluations')
    checked=meta.get('checked')
    if checked is not None:
        require(type(checked) is list and len(checked)==5 and all(type(x) is str for x in checked[:4]), 'checked')
        sources(checked[4])
    return data


def atomic_write(path, data, new=False, *, max_bytes=MAX_WORK_BYTES, before_commit=None):
    """before_commit(temp path) runs on the finished temporary file; an exception there leaves the target as it was."""
    validate_work(data)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.draft_', suffix='.tmp', delete=False) as file:
            temp=Path(file.name)
            remaining = max_bytes

            class BoundedWriter:
                def write(self, chunk):
                    nonlocal remaining
                    remaining -= len(chunk.encode('utf-8'))
                    if os.linesep == '\r\n':
                        remaining -= chunk.count('\n')
                    if remaining < 0:
                        raise ValueError('저장할 작업 JSON의 크기 제한을 초과했습니다.')
                    file.write(chunk)

            json.dump(data, BoundedWriter(), ensure_ascii=False, indent=2, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        if before_commit is not None:
            before_commit(temp)
        if new:
            # Windows rename는 기존 파일이 있으면 실패하므로 덮어쓰지 않습니다.
            with _new_work_lock(path):
                if path.exists():
                    raise FileExistsError('같은 이름의 작업 파일이 이미 있습니다.')
                os.rename(temp,path)
        else:
            os.replace(temp,path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()
