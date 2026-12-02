"""Pure historical AI record contract. No files, clock, UUID generation or API.

Checksums detect internal changes, not authorship or authentic AI execution.
Historical windows cannot prove their parent document hash after it changes.
"""
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import uuid
from functools import wraps

from claim_review import review_claims
from gemini_wire import MODEL as GEMINI_MODEL, bind_review_wire
from manual_sources import revision, text_hash, validate_sources
from semantic_review import (ALGORITHM, INSTRUCTIONS, response_schema, build_request,
                             validate_result, parse_response, SemanticReviewError)

MAX_RECORD_BYTES = 128 * 1024
MAX_BUNDLE_BYTES = 384 * 1024
MAX_RECORDS = 3
V1_PROMPT_SHA256 = "b89029109dcbd28209c6484d22511f9784f8f6301a63dc4c2d8e7b803f43736a"
V1_SCHEMA_SHA256 = "eb9f80e4fd421a8ce4963a520d6d752b5f0a475641426bdbd3a31ee491072fad"
FIELDS = {'version','record_id','created_at','origin_work_id','model','review_algorithm',
          'semantic_algorithm','prompt_sha256','schema_sha256','input_binding','claims',
          'source_pairs','ai_result','confirmed_at','record_sha256','draft_title'}


class SemanticRecordError(ValueError):
    """Fixed messages only; never embed original data or vendor errors."""


class SemanticRecordLimitError(SemanticRecordError):
    pass


class UnsupportedSemanticRecordError(SemanticRecordError):
    """Unsupported historical format or validator version; never auto-migrate."""


def _safe_input(function):
    @wraps(function)
    def safe(*args,**kwargs):
        try:return function(*args,**kwargs)
        except SemanticRecordError:raise
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):
            raise SemanticRecordError('기록 입력의 구조·자료형·값이 올바르지 않습니다.') from None
    return safe


def _encode(value,limit):
    # Bound complexity and strings BEFORE deepcopy or full JSON serialization.
    count=0
    def visit(v,depth=0):
        nonlocal count
        count+=1
        if depth>24 or count>20000: raise SemanticRecordLimitError('기록 구조 제한을 초과했습니다.')
        if type(v) is dict:
            for k,item in v.items():
                if type(k) is not str: raise SemanticRecordError('기록 필드는 문자열이어야 합니다.')
                visit(k,depth+1);visit(item,depth+1)
        elif type(v) is list:
            for item in v:visit(item,depth+1)
        elif type(v) is str:
            if len(v)>limit: raise SemanticRecordLimitError('기록 크기 제한을 초과했습니다.')
        elif type(v) is int:
            if not -1_000_000<=v<=1_000_000: raise SemanticRecordError('기록 정수 범위가 올바르지 않습니다.')
        elif type(v) not in (bool,type(None)):
            raise SemanticRecordError('기록 자료형이 올바르지 않습니다.')
    visit(value)
    try:
        chunks=[];size=0
        for chunk in json.JSONEncoder(ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).iterencode(value):
            raw=chunk.encode('utf-8');size+=len(raw)
            if size>limit: raise SemanticRecordLimitError('기록 크기 제한을 초과했습니다.')
            chunks.append(raw)
        return b''.join(chunks)
    except SemanticRecordError:raise
    except (ValueError,UnicodeError,RecursionError):
        raise SemanticRecordError('기록을 JSON으로 표현할 수 없습니다.') from None


def _hash(value):return hashlib.sha256(_encode(value,MAX_RECORD_BYTES)).hexdigest()


@_safe_input
def record_sha256(record):
    """Canonical JSON SHA-256 excluding only record_sha256; no normalization of text."""
    if type(record) is not dict:raise SemanticRecordError('기록 구조가 올바르지 않습니다.')
    return _hash({k:v for k,v in record.items() if k!='record_sha256'})


def _hex(value):
    return type(value) is str and len(value)==64 and all(c in '0123456789abcdef' for c in value)


def _time(value):
    try:
        if type(value) is not str:raise ValueError()
        dt=datetime.fromisoformat(value)
        if dt.utcoffset() is None:raise ValueError()
        return dt
    except ValueError:raise SemanticRecordError('기록 시각에는 유효한 시간대가 필요합니다.') from None


def _keys(obj,keys):
    if type(obj) is not dict or set(obj)!=set(keys):raise SemanticRecordError('기록의 허용 필드가 올바르지 않습니다.')


def _prepared(record):
    """Reconstruct a MEMORY validation packet, never an executable request body."""
    binding=record['input_binding']
    _keys(binding,{'draft_sha256','title_sha256','sources_revision','context_revision'})
    if not all(_hex(v) for v in binding.values()):raise SemanticRecordError('입력 버전 해시가 올바르지 않습니다.')
    claims=deepcopy(record['claims']);pairs=record['source_pairs']
    if type(claims) is not list or not 1<=len(claims)<=3 or type(pairs) is not list or len(pairs)>9:
        raise SemanticRecordError('기록 주장·자료 쌍 제한이 올바르지 않습니다.')
    sentence_ids=set();expected_pairs=[]
    for s in claims:
        _keys(s,{'sentence_id','start','end','text','candidates'})
        if (not _hex(s['sentence_id']) or s['sentence_id'] in sentence_ids or type(s['text']) is not str or
                type(s['start']) is not int or type(s['end']) is not int or not 0<=s['start']<s['end']<=20000 or
                len(s['text'])!=s['end']-s['start'] or len(s['text'])>2000):
            raise SemanticRecordError('기록 문장 위치·식별자가 올바르지 않습니다.')
        # Reuse 4A sentence identity definition.
        if text_hash(json.dumps([s['start'],s['end'],s['text']],ensure_ascii=False))!=s['sentence_id']:
            raise SemanticRecordError('기록 문장 식별자가 본문과 일치하지 않습니다.')
        sentence_ids.add(s['sentence_id'])
        if type(s['candidates']) is not list or not 1<=len(s['candidates'])<=3:raise SemanticRecordError('기록 후보 수가 올바르지 않습니다.')
        ids=set()
        for c in s['candidates']:
            _keys(c,{'candidate_id','source_id','source_sha256','source_title','classification','excerpt','context','provenance_status'})
            if (not _hex(c['candidate_id']) or c['candidate_id'] in ids or not _hex(c['source_sha256']) or
                    type(c['source_id']) is not str or not 1<=len(c['source_id'])<=512 or
                    type(c['source_title']) is not str or len(c['source_title'])>16000 or
                    c['classification'] not in ('related','review_only') or
                    c['provenance_status'] not in ('not_checked','not_available','unchanged','modified_since_registration')):
                raise SemanticRecordError('기록 후보 참조가 올바르지 않습니다.')
            ids.add(c['candidate_id'])
            w=c['context'];e=c['excerpt']
            _keys(w,{'radius','start','end','text'});_keys(e,{'start','end'})
            if (any(type(v) is not int for v in (w['radius'],w['start'],w['end'],e['start'],e['end'])) or
                    w['radius'] not in (120,400) or type(w['text']) is not str or
                    not 0<=w['start']<=e['start']<e['end']<=w['end']<=200000 or
                    len(w['text'])!=w['end']-w['start'] or len(w['text'])>1200 or e['end']-e['start']>400 or
                    w['start']!=max(0,e['start']-w['radius']) or w['end']>e['end']+w['radius']):
                raise SemanticRecordError('기록 근거 문맥과 위치가 일치하지 않습니다.')
            e['text']=w['text'][e['start']-w['start']:e['end']-w['start']]
        from itertools import combinations
        expected_pairs.extend(dict(sentence_id=s['sentence_id'],left_candidate_id=a['candidate_id'],right_candidate_id=b['candidate_id'])
                              for a,b in combinations(s['candidates'],2) if a['source_id']!=b['source_id'])
    if _encode(pairs,MAX_RECORD_BYTES)!=_encode(expected_pairs,MAX_RECORD_BYTES):raise SemanticRecordError('기록 자료 쌍이 후보와 일치하지 않습니다.')
    # Citation validation uses the unchanged 4B response validator against preserved windows.
    if type(record['ai_result']) is not dict:raise SemanticRecordError('AI 기록 구조가 올바르지 않습니다.')
    data=dict(version=1,algorithm=record['semantic_algorithm'],review_algorithm=record['review_algorithm'],
              context_revision=binding['context_revision'],draft_title=record['draft_title'],claims=claims,source_pairs=pairs)
    data['input_revision']=_hash(data)
    return dict(input=data,body=_encode({'model':record['model']},MAX_RECORD_BYTES),local_results=[],request_revision=record['record_sha256'])


@_safe_input
def validate_record(record):
    """Internal historical validation, not currentness or AI provenance authentication."""
    _encode(record,MAX_RECORD_BYTES)
    _keys(record,FIELDS)
    if type(record['version']) is not int or record['version']!=1:raise UnsupportedSemanticRecordError('지원하지 않는 기록 버전입니다.')
    try:
        if type(record['record_id']) is not str or str(uuid.UUID(record['record_id']))!=record['record_id']:raise ValueError()
    except ValueError:raise SemanticRecordError('기록 UUID가 올바르지 않습니다.') from None
    if _time(record['confirmed_at'])>_time(record['created_at']):raise SemanticRecordError('확인 시각이 기록 생성 이후입니다.')
    _keys(record['input_binding'],{'draft_sha256','title_sha256','sources_revision','context_revision'})
    if type(record['draft_title']) is not str or len(record['draft_title'])>500 or text_hash(record['draft_title'])!=record['input_binding'].get('title_sha256'):
        raise SemanticRecordError('기록 제목과 해시가 일치하지 않습니다.')
    work=record['origin_work_id']
    if type(work) is not str or not 1<=len(work)<=256 or any(c in work for c in '/\\') or any(ord(c)<32 for c in work):
        raise SemanticRecordError('원래 작업 식별자가 올바르지 않습니다.')
    if (type(record['model']) is not str or not 1<=len(record['model'])<=100 or
            record['semantic_algorithm']!=ALGORITHM or record['review_algorithm']!='claim_review_v1' or
            record['prompt_sha256']!=V1_PROMPT_SHA256 or record['schema_sha256']!=V1_SCHEMA_SHA256 or
            text_hash(INSTRUCTIONS)!=V1_PROMPT_SHA256 or _hash(response_schema())!=V1_SCHEMA_SHA256):
        raise UnsupportedSemanticRecordError('지원하지 않는 기록 알고리즘·프롬프트·스키마입니다.')
    if not _hex(record['record_sha256']) or record_sha256(record)!=record['record_sha256']:
        raise SemanticRecordError('기록 내용 해시가 일치하지 않습니다.')
    try:
        prepared=_prepared(record)
        payload=dict(status='completed',output=[dict(type='message',role='assistant',status='completed',
                     content=[dict(type='output_text',text=_encode(record['ai_result'],32*1024).decode())])])
        parse_response(_encode(payload,MAX_RECORD_BYTES),prepared)
    except SemanticRecordError:raise
    except (ValueError,TypeError,KeyError,RecursionError):
        raise SemanticRecordError('기록의 AI 판단·인용 구조가 올바르지 않습니다.') from None
    return deepcopy(record)


@_safe_input
def create_record(result,review,draft,sources,title='',*,selections,model,record_id,created_at,
                  origin_work_id,confirmed_at,confirmed_revision,context_radius=120,provenance=None,standard_tier=False):
    """Caller explicitly archives a human-confirmed result; no time/ID generation.

    confirmed_revision binds the previous human acknowledgment, not API consent.
    """
    try:
        _encode(result,MAX_RECORD_BYTES)
        prepared=build_request(review,draft,sources,title,selections=selections,model=model,
                               context_radius=context_radius,provenance=provenance,standard_tier=standard_tier)
        if model == GEMINI_MODEL and prepared['input']['claims']:
            prepared = bind_review_wire(prepared)
        checked=validate_result(result,prepared)
        if type(confirmed_revision) is not str or confirmed_revision!=prepared['request_revision'] or checked['execution']!='ai_assisted':
            raise SemanticRecordError('현재 AI 결과에 대한 사람 확인이 필요합니다.')
        # No-candidate local-only decisions are not AI records; omit them from archive.
        claims=deepcopy(prepared['input']['claims'])
        for s in claims:
            for c in s['candidates']:del c['excerpt']['text']
        record=dict(version=1,draft_title=title,record_id=record_id,created_at=created_at,origin_work_id=origin_work_id,
                    model=model,review_algorithm=review['algorithm'],semantic_algorithm=ALGORITHM,
                    prompt_sha256=text_hash(INSTRUCTIONS),schema_sha256=_hash(response_schema()),
                    input_binding=dict(draft_sha256=text_hash(draft),title_sha256=text_hash(title),
                                       sources_revision=revision(sources),context_revision=review['context_revision']),
                    claims=claims,source_pairs=deepcopy(prepared['input']['source_pairs']),
                    ai_result=deepcopy(checked['ai_result']),confirmed_at=confirmed_at)
        record['record_sha256']=record_sha256(record)
        return validate_record(record)
    except SemanticRecordError:raise
    except (ValueError,TypeError,KeyError,RecursionError):
        raise SemanticRecordError('검증된 결과와 당시 입력으로 기록을 생성할 수 없습니다.') from None


@_safe_input
def validate_records(bundle=None):
    """Absent optional field in legacy JSON means an empty bundle, never a rewrite."""
    if bundle is None:return {'version':1,'records':[]}
    _encode(bundle,MAX_BUNDLE_BYTES);_keys(bundle,{'version','records'})
    if type(bundle['version']) is not int or bundle['version']!=1:
        raise UnsupportedSemanticRecordError('지원하지 않는 기록 묶음 버전입니다.')
    if type(bundle['records']) is not list:raise SemanticRecordError('기록 묶음 구조가 올바르지 않습니다.')
    if len(bundle['records'])>MAX_RECORDS:raise SemanticRecordLimitError('작업당 기록 3개 제한을 초과했습니다.')
    seen=set()
    for r in bundle['records']:
        valid=validate_record(r)
        if valid['record_id'] in seen:raise SemanticRecordError('기록 ID가 중복됩니다.')
        seen.add(valid['record_id'])
    return deepcopy(bundle)


@_safe_input
def append_record(bundle,record):
    """Never delete/replace/truncate existing records, including duplicate IDs."""
    existing=validate_records(bundle);new=validate_record(record)
    existing['records'].append(new)
    return validate_records(existing)


@_safe_input
def evaluate_currentness(record,draft,sources,title=''):
    record=validate_record(record)
    def unconfirmed():
        return dict(status='historical',input_match=False,reference_status='historical_unconfirmed',human_review_required=True,publication_ready=False)
    try:
        if type(draft) is not str or type(title) is not str:raise SemanticRecordError('현재 원고·제목은 문자열이어야 합니다.')
        validate_sources(sources)
        current=dict(draft_sha256=text_hash(draft),title_sha256=text_hash(title),sources_revision=revision(sources))
        binding=record['input_binding'];matches=all(current[k]==binding[k] for k in current)
        if matches:
            review=review_claims(draft,sources,title)
            if review['context_revision']!=binding['context_revision']:matches=False
            for claim in record['claims']:
                if draft[claim['start']:claim['end']]!=claim['text']:return unconfirmed()
                sentence=next((s for s in review['sentences'] if s['sentence_id']==claim['sentence_id']),None)
                for c in claim['candidates']:
                    candidate=next((r['candidate'] for r in sentence['candidates'] if r['candidate']['candidate_id']==c['candidate_id']),None) if sentence else None
                    source=next((s for s in sources if s['source_id']==c['source_id']),None)
                    w=c['context'];e=c['excerpt']
                    if (candidate is None or source is None or source['sha256']!=c['source_sha256'] or
                            source['title']!=c['source_title'] or candidate['classification']['status']!=c['classification'] or
                            w['end']!=min(len(source['text']),e['end']+w['radius']) or candidate['start']!=e['start'] or candidate['end']!=e['end'] or
                            source['text'][w['start']:w['end']]!=w['text']):
                        return unconfirmed()
        return dict(status='historical',input_match=matches,reference_status='current_registration_match' if matches else 'historical_unconfirmed',
                    human_review_required=True,publication_ready=False)
    except SemanticRecordError:raise
    except (ValueError,TypeError,KeyError):
        raise SemanticRecordError('현재 입력을 검증할 수 없습니다.') from None
