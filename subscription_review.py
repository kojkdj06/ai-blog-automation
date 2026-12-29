"""구독 AI(공식 CLI)로 문장-근거 대조 '의견'을 받는 경로. 판정은 하지 않는다(assisted_review·simple_review 참고).

규칙(설계 문서 'AI 근거 검토 자동화 설계 조사', 12/26 koj 선택 "AI 통과분은 한 번에"):
- 실행 파일이 AIBLOG_SUBSCRIPTION_REVIEW=<공급자 키>를 넣었을 때만 켜진다. 화면을 여는 것만으로는 아무것도 보내지 않는다.
- 버튼 1번(동의 1번) = 화면에 보인 문장 전체. 문장 3개씩 나눠 차례로 CLI를 실행하고, 실행마다 원장에 1건씩 남긴다.
  같은 묶음을 다시 보내지 않는다. 다른 AI·API 키로의 자동 전환 없음.
  로그인·한도·시간 초과·실행 오류면 남은 묶음도 멈춘다. 답의 형식·인용이 틀린 문장만 버리고 다음 묶음으로 넘어간다.
  다른 화면으로 옮기거나 원고·자료가 바뀌면 남은 묶음은 보내지 않는다. 다음 묶음은 이 화면이 떠 있을 때만 시작한다.
- CLI는 별도 스레드에서 돌고 답은 실행 객체(_Run)에 먼저 담는다. 도는 동안 버튼을 눌러 화면이 다시 그려져도 답을 잃지 않는다.
- 실행 전: 공급자 목록(코드 고정)·약관 상태 확인 → API 키 등 환경변수 제거(허용 목록) → 로그인 방식이
  구독 로그인인지 확인 → 원장 1건 예약. 하나라도 어긋나면 실행하지 않는다.
- 보내는 것: 공개 HTTPS로 수집했고 원본 추적이 '변경 없음'인 등록 자료의 구절과 앞뒤 120자, 원고 문장, 제목,
  그 문장 앞의 원고(소제목부터, 최대 600자쯤, 공개 자료를 인용한 문장만. '서울시' 같은 대상이 앞에 적힌 문장을 AI가 제대로 읽도록. 근거로는 쓰지 않음).
  직접 붙여 넣은 자료·참고 메모·연락처가 들어간 문맥은 보내지 않는다.
- 결과는 기존 parse_response로 검사(인용한 글자가 보낸 원문에 그대로 있어야 하고 평가를 빠뜨려도 안 됨). 문장별로 검사해
  틀린 문장만 버린다. 버린 문장은 사람이 직접 본다.
- 의견은 세션에만 있고 원고·제목·자료가 바뀌면 지워진다.
"""
from collections import namedtuple
from datetime import datetime, timezone
from hashlib import sha256
from itertools import combinations
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import uuid

from case_evidence import cited_sources, is_heading_line
from claim_review import check_source_link
from evidence_candidates import context_revision
from final_review import FIXED
from gemini_operating import _response_scan, _sensitive, _verify_public
from gemini_wire import semantic_envelope
from manual_sources import revision
from review_providers import RUNNERS, ProviderError, get
from semantic_review import (INSTRUCTIONS, MAX_REQUEST_BYTES, SemanticReviewError, SemanticSourceError, parse_response,
                             response_schema)
import subscription_usage as usage
from workspace_ui import VISIT

ENV_SWITCH = 'AIBLOG_SUBSCRIPTION_REVIEW'
MAX_SENTENCES, MAX_CANDIDATES = 3, 3
RADIUS = 120  # 구절과 함께 보내는 앞뒤 글자 수
MAX_STDOUT = 256 * 1024
LOGIN_TIMEOUT = 30
SECONDS_PER_RUN = 30  # 화면 안내용. 12/13 실제 시험 1회(3문장)가 26초
# 답을 받았지만 쓸 수 없는 경우. 그 묶음만 버리고 다음 묶음은 이어서 보낸다. 그 밖의 오류는 모두 멈춘다.
UNUSABLE_ANSWER = frozenset({'CITATION', 'RESULT_SCHEMA', 'RESULT_UNKNOWN', 'OUTPUT_MISSING'})
DIMENSION_LABELS = dict(business='사업', target='대상', period='기간', amount='금액', conditions='조건')
OPINIONS, JOBS, QUEUE, MESSAGE = ('subscription_opinions', 'subscription_jobs', 'subscription_queue',
                                  'subscription_message')
RUN_LABEL = '동의하고 AI에 검수 맡기기'
SYSTEM_SUFFIX = (' 사람은 supports_in_context가 나온 문장을 하나씩 다시 읽지 않을 수 있습니다. 그 구절과 문맥만으로 문장의 모든 주장'
                 '(누가·무엇을·숫자·날짜·대상·조건·원인·예정인지 확정인지)이 확인될 때만 supports_in_context를 쓰세요.'
                 ' 조금이라도 애매하면 쓰지 마세요.'
                 ' draft_context는 각 문장 바로 앞에 있는 원고(소제목 포함)입니다. 이 문장이 누구·무엇·언제를 말하는지 읽는 데만 쓰고, 근거로 쓰거나 인용하지 마세요.'
                 ' 대상이나 시기가 draft_context에 분명히 적혀 있으면 문장에 다시 적지 않았다는 이유만으로 빠졌다고 하지 마세요.'
                 ' [생략]은 보내지 않은 원고가 있다는 표시입니다. 가리키는 대상이나 시기가 생략된 곳에 있을 수 있으면 omits_qualifications를 쓰세요.'
                 ' draft_context에도 없으면 빠진 것입니다. draft_context와 이어 읽은 뜻이 구절과 다르면 contradicts_in_context를 쓰세요.'
                 ' 구절이 문장과 다른 말을 하면 contradicts_in_context, 구절에 적힌 조건·범위·예외가 문장에서 빠져 독자가 틀리게 이해할 수 있으면 '
                 'omits_qualifications, 구절이 문장의 주장을 다루지 않으면 insufficient_evidence를 쓰세요.'
                 ' missing_dimensions는 outcome이 omits_qualifications일 때만 채우고, 다른 outcome에서는 빈 배열로 두세요.'
                 ' assessments에는 required_assessments의 모든 줄에 대해 빠짐없이 하나씩 답하세요. 한 구절로 이미 판단이 섰어도 나머지 구절을 생략하지 마세요.'
                 ' source_relations에는 source_pairs에 있는 쌍만 넣고, source_pairs가 비어 있으면 빈 배열로 두세요.'
                 ' business_relation과 scope_relation이 둘 다 same이 아니면 content_relation은 undetermined로 두세요.'
                 ' 인용은 context.text에서 글자·띄어쓰기를 그대로 옮기세요. reason은 중학생도 알 수 있는 200자 이내의 한국어로 쓰세요.'
                 ' 응답은 지정된 JSON 형식 하나로만 하세요. 도구를 사용하지 마세요.')


# 자료 간 상충 의심 구절(RIVALS 묶음)에만 덧붙인다. 문장 대조에 쓰는 지시문은 실제 시험을 거친 그대로 둔다.
RIVAL_SUFFIX = (' 이번 구절들은 문장의 근거가 아니라, 문장과 다르게 말할지도 모르는 다른 구절입니다. 구절이 문장과 같은 대상을 다르게 말하는지만 보세요.'
                ' 같은 대상·같은 조건·같은 시기인데 값이나 뜻이 다르면 contradicts_in_context를 쓰세요.'
                ' 대상·사례·조건·시기가 분명히 달라서 값이 다른 것(예: 하루 8시간 근무와 하루 4시간 근무)은 insufficient_evidence를 쓰세요.'
                ' 문장이 말하는 것을 구절도 똑같이 말하면 supports_in_context를 쓰세요. 구절에 다른 정보가 더 있는 것은 괜찮습니다.'
                ' 같은 대상인지 분명하지 않으면 undetermined를 쓰세요.')
SENTENCES, RIVALS = 'sentences', 'rivals'
MAX_RIVALS = 9  # 답 형식(response_schema)이 한 번에 받는 평가 수


class SubscriptionReviewError(ValueError):
    """화면에 보여 줄 고정 문구와 코드. 원격 응답 본문·키·경로를 담지 않는다."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def active_provider(environ=None):
    """실행 파일이 켠 공급자. 꺼져 있거나 목록 밖·약관 미확인이면 None(다른 공급자로 바꾸지 않음)."""
    key = (os.environ if environ is None else environ).get(ENV_SWITCH, '')
    if not key:
        return None
    try:
        return get(key)
    except ProviderError:
        return None


def identity(state, provider):
    values = [state.get('active_work_id'), state.get('draft', ''), state.get('draft_title', ''),
              revision(state.get('manual_sources', [])), provider.key]
    return sha256(json.dumps(values, ensure_ascii=False).encode('utf-8')).hexdigest()


def opinions(state, provider):
    """현재 원고·자료·공급자에 맞는 AI 의견만. 하나라도 바뀌면 지운다. failed는 답을 받았지만 버린 문장과 이유.

    rivals는 상충 의심 구절에 대한 의견 {(sentence_id, candidate_id): 의견}, rivals_failed는 그 답을 버린 것. 문장 판정에는 쓰지 않는다."""
    data = state.get(OPINIONS)
    current = identity(state, provider)
    if not isinstance(data, dict) or data.get('identity') != current:
        data = dict(identity=current, items={}, failed={}, rivals={}, rivals_failed=set())
        state[OPINIONS] = data
        state.pop(JOBS, None)
        state.pop(MESSAGE, None)
    return data


def _public(root, row):
    try:
        _verify_public(root, [row])
        return True
    except Exception:
        return False


def _safe_text(text):
    try:
        _sensitive(text, public=True, contacts=True)
        return True
    except Exception:
        return False


def _entries(state, root):
    """구절 후보 하나를 보낼 모양(앞뒤 120자 문맥 포함)으로 바꾸는 함수. 보낼 수 없는 구절이면 None."""
    title, sources = state.get('draft_title', ''), state.get('manual_sources', [])
    owners = {row['source_id']: row for row in sources}
    public = {sid: _public(root, row) for sid, row in owners.items()}

    def entry(sentence, candidate):
        source = owners.get(candidate['source_id'])
        if source is None or not public[source['source_id']] or check_source_link(candidate, sources)['status'] != 'linked':
            return None
        start, end = max(0, candidate['start'] - RADIUS), min(len(source['text']), candidate['end'] + RADIUS)
        window = source['text'][start:end]
        if not _safe_text(' '.join((title, sentence['text'], candidate['title'], candidate['excerpt'], window))):
            return None
        return dict(candidate_id=candidate['candidate_id'], source_id=candidate['source_id'],
                    source_sha256=candidate['source_sha256'], source_title=candidate['title'],
                    classification=candidate['classification']['status'],
                    excerpt=dict(start=candidate['start'], end=candidate['end'], text=candidate['excerpt']),
                    context=dict(radius=RADIUS, start=start, end=end, text=window), provenance_status='unchanged')
    return entry


def plan(state, rows, root):
    """보낼 문장과 구절(문장당 최대 3개). ([(문장, [구절])], 못 보내는 문장 {sentence_id: 이유}).

    화면에 보이는 구절(근거 묶음)만 보낸다. 다른 방법으로 다시 찾은 구절을 보내면 AI가 동의해도 화면에서 고를 수 없다."""
    entry = _entries(state, root)
    planned, skipped = [], {}
    for row in rows:
        sentence, sid = row['sentence'], row['sentence']['sentence_id']
        candidates = [*sentence['candidates'], *sentence.get('review_candidates', ())]
        if not candidates:
            skipped[sid] = '비교할 원문 구절을 찾지 못함'
            continue
        # 앱이 고른 근거를 먼저, 그다음 문장이 인용한 자료의 구절을 보낸다. 사람이 화면에서 보는 구절을 AI도 보게 한다.
        cited = cited_sources(sentence['text'])
        of_cited = lambda c: not cited or c['source_id'].casefold() in cited
        chosen = []
        for candidate in sorted(candidates, key=lambda c: (c['candidate_id'] != row['selected'], not of_cited(c))):
            found = entry(sentence, candidate)
            if found:
                chosen.append(found)
            if len(chosen) == MAX_CANDIDATES:
                break
        if not chosen:
            skipped[sid] = '앱이 수집한 공개 자료가 아니거나 연락처 등이 들어 있어 보낼 수 없음'
        elif not any(map(of_cited, chosen)):  # 다른 자료만 보내면 AI가 동의해도 근거가 되지 않는다
            skipped[sid] = '문장이 인용한 자료에서 보낼 수 있는 구절을 찾지 못함'
        else:
            planned.append((sentence, chosen))
    return planned, skipped


OMITTED = '[생략]'


def _before(draft, start, sentences, public, fixed=()):
    """문장 앞의 원고: 가장 가까운 소제목과, 그 뒤 문장 중 공개 자료만 인용한 것. 뺀 자리에는 [생략]을 남긴다.

    인용이 없거나 직접 붙여 넣은 자료를 인용한 문장은 그 자료의 내용일 수 있고, 사람이 "수정 필요"로 판정한 문장(fixed)은
    틀린 단서라서 뺀다. 문장이 소제목으로 시작하면 앞 문단은 다른 이야기이므로 빈 글자."""
    if re.match(r'#{1,6}\s', draft[start:]):
        return ''
    headings = [m.start() for m in re.finditer(r'(?<!\S)#{1,6}\s', draft[:start])]
    since = headings[-1] if headings else 0
    section = [s['text'] for s in sentences if since <= s['start'] and s['end'] <= start]
    private = any(cited_sources(text) - public for text in section)  # 이 구역의 소제목도 비공개 자료의 내용일 수 있다
    parts = []
    for text in section:
        cited = cited_sources(text)
        usable = cited <= public if cited else is_heading_line(text) and not private
        if usable and text not in fixed and _safe_text(text):
            parts.append(re.sub(r'\s*\[자료 ID:[^\]]*\]', '', text).strip())
        elif parts[-1:] != [OMITTED]:
            parts.append(OMITTED)
    text = ' '.join(parts)
    return text if len(text) <= 600 else f'{text[:200]} {OMITTED} {text[-400:]}'


ID_FIELDS = ('sentence_id', 'candidate_id', 'left_candidate_id', 'right_candidate_id', 'source_id', 'input_revision')


def _short_names(data):
    """긴 ID → 짧은 이름(s1, c1, r1). AI가 64글자 번호를 옮겨 적다 틀려 답을 통째로 버린 일이 있어(12/27) 짧게 바꿔 보낸다."""
    candidates = [c for claim in data['claims'] for c in claim['candidates']]
    names = {data['input_revision']: 'v1'}
    for letter, ids in (('s', [c['sentence_id'] for c in data['claims']]), ('c', [c['candidate_id'] for c in candidates]),
                        ('r', [c['source_id'] for c in candidates])):
        names.update((long, f'{letter}{number}') for number, long in enumerate(dict.fromkeys(ids), 1))
    return names


def _rename(value, names):
    """ID 칸의 값만 바꾼 사본. 목록에 없는 값은 그대로 두어 검사에서 거부되게 한다."""
    if type(value) is dict:
        return {k: names.get(v, v) if k in ID_FIELDS and type(v) is str else _rename(v, names) for k, v in value.items()}
    return [_rename(v, names) for v in value] if type(value) is list else value


def _ledger_digest(args, prompt):
    return sha256(json.dumps([args, prompt.decode('utf-8')], ensure_ascii=False).encode('utf-8')).hexdigest()


def instructions(kind):
    return INSTRUCTIONS + SYSTEM_SUFFIX + (RIVAL_SUFFIX if kind == RIVALS else '')


def rival_jobs(state, asked, root, provider):
    """상충 의심 구절을 묻는 요청들. asked는 [(근거 묶음의 문장, 구절 후보)]. 한 번에 문장 3개·구절 9개까지. 보낼 수 없는 구절은 뺀다."""
    entry, groups = _entries(state, root), [{}]
    for sentence, candidate in asked:
        found, sid = entry(sentence, candidate), sentence['sentence_id']
        if found is None:
            continue
        group = groups[-1]
        if sum(len(entries) for _, entries in group.values()) == MAX_RIVALS or len(group.keys() | {sid}) > MAX_SENTENCES:
            group = {}
            groups.append(group)
        group.setdefault(sid, (sentence, []))[1].append(found)
    jobs = []
    for group in filter(None, groups):
        try:
            jobs.append(_request(state, list(group.values()), root, provider, RIVALS))
        except SubscriptionReviewError:
            pass  # 묻지 못한 구절은 '자료 간 상충' 칸에 그대로 남아 사람이 본다
    return jobs


def _request(state, planned, root, provider, kind):
    """요청 하나(로컬 계산만). planned는 [(문장, [구절])]. 보낼 수 없으면 SubscriptionReviewError."""
    draft, title, sources = state.get('draft', ''), state.get('draft_title', ''), state.get('manual_sources', [])
    book = state['evidence_candidates']
    sentences = book['sentences']
    if book['context_revision'] != context_revision(draft, sources, title):
        raise SubscriptionReviewError('CHANGED', '원고나 자료가 바뀌어 근거를 다시 연결해야 함')
    data = dict(version=1, algorithm='subscription_review_v2', context_revision=book['context_revision'],
                draft_title=title, claims=[
        dict(sentence_id=sentence['sentence_id'], start=sentence['start'], end=sentence['end'], text=sentence['text'], candidates=entries)
        for sentence, entries in planned], source_pairs=[] if kind == RIVALS else [
            dict(sentence_id=sentence['sentence_id'], left_candidate_id=left['candidate_id'], right_candidate_id=right['candidate_id'])
            for sentence, entries in planned for left, right in combinations(entries, 2) if left['source_id'] != right['source_id']])
    data['input_revision'] = sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    # parse_response가 읽는 칸들. 이 형식은 의미 대조(semantic_review.build_request)와 같다.
    prepared = dict(input=data, request_revision=data['input_revision'], local_results=[],
                    body=json.dumps(dict(model=provider.request_model)).encode('utf-8'))
    chosen_sources = {c['source_id'] for claim in data['claims'] for c in claim['candidates']}
    try:
        _sensitive(json.dumps(data, ensure_ascii=False), public=True, contacts=True)
    except Exception:
        raise SubscriptionReviewError('NOT_PUBLIC', '공개 자료 확인 또는 민감정보 검사를 통과하지 못함') from None
    runner = RUNNERS[provider.key]
    args = provider.check_args(runner['run_args'](response_schema(), instructions(kind)))
    public = {row['source_id'].casefold() for row in sources if _public(root, row)}
    before = {claim['sentence_id']: _before(draft, claim['start'], sentences, public, state.get(FIXED, ())) for claim in prepared['input']['claims']}
    names = _short_names(prepared['input'])
    sent = _rename(dict(prepared['input'], draft_context=[
        dict(sentence_id=sid, text=text) for sid, text in before.items() if text and _safe_text(text)]), names)
    sent['required_assessments'] = [dict(sentence_id=claim['sentence_id'], candidate_id=c['candidate_id'])
                                    for claim in sent['claims'] for c in claim['candidates']]
    prompt = json.dumps(sent, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    if len(prompt) > MAX_REQUEST_BYTES:
        raise SubscriptionReviewError('REQUEST', '대조 요청을 만들지 못함(보낼 글이 너무 긺)')
    summary = dict(sentences=len(prepared['input']['claims']), sources=sorted(chosen_sources),
                   chars=len(prompt.decode('utf-8')))
    return dict(prepared=prepared, sent=sent, names=names, args=args, prompt=prompt, digest=_ledger_digest(args, prompt),
                provider=provider.key, summary=summary, kind=kind)


def prepare(state, rows, root, provider, judged=(), asked=()):
    """아직 판정하지 않았고 AI도 보지 않은 문장 전체를 3개씩 나눈 요청들. (요청 목록, 못 보내는 문장).

    rows는 간편 검수의 사실 문장 줄(simple_review.fact_rows), judged는 이미 판정한 문장 ID,
    asked는 상충 의심 구절 [(문장, 구절 후보)](simple_review.conflict_view). 문장 대조에 함께 가는 구절은 또 묻지 않는다.
    로컬 계산만, 외부 호출 없음."""
    data = opinions(state, provider)
    rows = [row for row in rows if (sid := row['sentence']['sentence_id']) not in judged
            and sid not in data['items'] and sid not in data['failed']]
    known = data['rivals'].keys() | data['rivals_failed']
    asked = [(sentence, candidate) for sentence, candidate in asked
             if (sentence['sentence_id'], candidate['candidate_id']) not in known]
    if not rows:
        return rival_jobs(state, asked, root, provider), {}
    planned, skipped = plan(state, rows, root)
    jobs = []
    for start in range(0, len(planned), MAX_SENTENCES):
        part = planned[start:start + MAX_SENTENCES]
        try:
            jobs.append(_request(state, part, root, provider, SENTENCES))
        except SubscriptionReviewError as error:
            skipped.update((sentence['sentence_id'], str(error)) for sentence, _ in part)
    sent = {(claim['sentence_id'], c['candidate_id']) for job in jobs for claim in job['prepared']['input']['claims']
            for c in claim['candidates']}
    asked = [(sentence, candidate) for sentence, candidate in asked
             if (sentence['sentence_id'], candidate['candidate_id']) not in sent]
    return jobs + rival_jobs(state, asked, root, provider), skipped


def _cached_jobs(state, rows, root, provider, judged, asked):
    """화면을 다시 그릴 때마다 요청을 새로 만들지 않도록 둔다. 보내기 직전에는 항상 새로 만들어 비교한다(_start)."""
    data = opinions(state, provider)
    key = [data['identity'], [r['sentence']['sentence_id'] for r in rows], [r['selected'] for r in rows],
           sorted(judged), sorted(data['items']), sorted(data['failed']), len(data['rivals']), len(data['rivals_failed']),
           [(sentence['sentence_id'], candidate['candidate_id']) for sentence, candidate in asked]]
    cached = state.get(JOBS)
    if not cached or cached['key'] != key:
        jobs, skipped = prepare(state, rows, root, provider, judged, asked)
        cached = state[JOBS] = dict(key=key, jobs=jobs, skipped=skipped)
    return cached['jobs'], cached['skipped']


def _resolve(provider, env, which, windows=os.name == 'nt'):
    # Windows는 현재 폴더(앱 폴더)의 같은 이름 파일을 먼저 찾는다. 앱 폴더에 놓인 파일은 실행하지 않는다.
    found = which(provider.executable, path=env.get('PATH'))
    if found and Path(found).resolve().parent == Path.cwd().resolve():
        found = None
    usable = found and (not windows or Path(found).suffix.lower() == '.exe')
    if windows and not usable and env.get('USERPROFILE'):
        # 공식 Windows 설치 위치(code.claude.com/docs/en/setup). PATH에 없거나 예전 방식의 claude.cmd가 먼저 잡히는 경우가 있다.
        official = Path(env['USERPROFILE']) / '.local' / 'bin' / (provider.executable + '.exe')
        found = str(official) if official.is_file() else found
    if not found:
        raise SubscriptionReviewError('NOT_INSTALLED', 'claude 프로그램을 찾지 못했습니다. 이 PC에 Claude Code가 설치되어 있는지 확인하세요.')
    if windows and Path(found).suffix.lower() != '.exe':
        # .cmd/.bat는 명령 해석기를 거치므로 인자(JSON 형식)가 안전하게 전달된다고 보장할 수 없다.
        raise SubscriptionReviewError('UNSAFE_EXECUTABLE', 'claude가 .exe 실행 파일이 아닙니다(.cmd 등). 공식 설치 프로그램으로 '
                                                          '설치한 claude.exe만 사용합니다.')
    return found


def _locate_quotes(text, prepared):
    """AI가 세어 준 인용 위치(글자 번호)를 앱이 다시 센다. 인용한 글자가 보낸 문맥에 그대로 있을 때만 고치고,
    없으면 그대로 두어 parse_response가 거부하게 한다. AI는 글자는 정확히 옮겨도 번호를 자주 틀린다."""
    try:
        data = json.loads(text)
        windows = {c['candidate_id']: c['context'] for claim in prepared['input']['claims'] for c in claim['candidates']}
        for quote in [q for part in ('assessments', 'source_relations') for row in data[part] for q in row['citations']]:
            window = windows[quote['candidate_id']]
            places, at = [], window['text'].find(quote['text'])
            while quote['text'] and at >= 0:
                places.append(window['start'] + at)
                at = window['text'].find(quote['text'], at + 1)
            if places:
                quote['start'] = min(places, key=lambda place: abs(place - quote['start']))
                quote['end'] = quote['start'] + len(quote['text'])
        return json.dumps(data, ensure_ascii=False)
    except (ValueError, TypeError, KeyError, AttributeError):
        return text


def _tidy(text, prepared):
    """판정이 느슨해지지 않는 형식 실수만 바로잡는다. 나머지는 그대로 두어 parse_response가 거부하게 한다.

    '일치'인데 빠진 조건을 적었으면 '빠짐'으로 바꾼다. '빠짐'인데 무엇이 빠졌는지 없으면 고치지 않고 버리게 둔다
    ('판단 못 함'으로 바꾸면 다른 구절이 일치일 때 지적이 사라지고 통과한다).
    묻지 않은 자료 쌍은 일치·판단 불가일 때만 뺀다."""
    try:
        data = json.loads(text)
        for row in data['assessments']:
            missing = list(dict.fromkeys(row['missing_dimensions']))
            if row['outcome'] == 'supports_in_context' and missing:
                row['outcome'] = 'omits_qualifications'
            row['missing_dimensions'] = missing if row['outcome'] == 'omits_qualifications' else []
        names = ('sentence_id', 'left_candidate_id', 'right_candidate_id')
        asked = {tuple(pair[n] for n in names) for pair in prepared['input']['source_pairs']}
        data['source_relations'] = [row for row in data['source_relations'] if tuple(row[n] for n in names) in asked
                                    or row['content_relation'] not in ('consistent', 'undetermined')]
        for row in data['source_relations']:
            if row['content_relation'] == 'consistent' and not row['business_relation'] == row['scope_relation'] == 'same':
                row['content_relation'] = 'undetermined'
        return json.dumps(data, ensure_ascii=False)
    except (ValueError, TypeError, KeyError, AttributeError):
        return text


def _check(text, job):
    """답을 문장별로 나눠 기존 규칙(parse_response)으로 검사한다. 틀린 문장만 버리고 dropped에 이유를 남긴다.

    모든 문장이 틀렸거나 묻지 않은 문장이 섞였으면 전체를 거부한다."""
    prepared = job['prepared']
    try:
        data = _rename(json.loads(text), {short: long for long, short in job['names'].items()})
        sids = [claim['sentence_id'] for claim in prepared['input']['claims']]
        rows = [row for part in ('assessments', 'source_relations') for row in data[part]]
        text = json.dumps(data, ensure_ascii=False)
        splittable = all(row['sentence_id'] in sids for row in rows)
    except (ValueError, TypeError, KeyError, AttributeError):
        splittable = False
    if not splittable:
        return dict(parse_response(semantic_envelope(text), prepared), dropped={})
    good, dropped, last = [], {}, None
    for sid in sids:
        only = lambda found: [row for row in found if row['sentence_id'] == sid]
        part = dict(prepared, input=dict(prepared['input'], claims=only(prepared['input']['claims']),
                                         source_pairs=only(prepared['input']['source_pairs'])))
        answer = json.dumps(dict(data, assessments=only(data['assessments']),
                                 source_relations=only(data['source_relations'])), ensure_ascii=False)
        try:
            good.append(parse_response(semantic_envelope(_tidy(_locate_quotes(answer, part), part)), part))
        except SemanticReviewError as error:
            dropped[sid], last = _unusable(error)[1], error
    if not good:
        raise last
    merged = {key: [row for result in good for row in result['ai_result'][key]] for key in ('assessments', 'source_relations')}
    return dict(good[0], ai_result=dict(good[0]['ai_result'], **merged), dropped=dropped)


def _unusable(error):
    # error.code는 코드에 고정된 이름이라 AI가 쓴 글이 섞이지 않는다
    if isinstance(error, SemanticSourceError):
        return 'CITATION', f'AI가 인용한 글자가 보낸 원문에 그대로 있지 않아 답을 버렸습니다(코드 {error.code}).'
    return 'RESULT_SCHEMA', f'AI 답의 형식이 규칙과 맞지 않아 답을 버렸습니다(코드 {error.code}).'


def execute(job, consent_id, *, runner=subprocess.run, which=shutil.which, environ=None, ledger=None,
            cancelled=lambda: False):
    """묶음 하나를 CLI로 한 번 보낸다. 실패하면 SubscriptionReviewError(자동 재시도·전환 없음).

    cancelled()가 참이면 원고를 보내기 전에 멈춘다. 이미 보낸 뒤에는 답을 기다린다."""
    provider = active_provider(environ)
    if provider is None or provider.key != job['provider']:
        raise SubscriptionReviewError('DISABLED', '구독 AI 대조가 켜져 있지 않습니다. 실행 파일에서 켠 경우에만 쓸 수 있습니다.')
    steps = RUNNERS[provider.key]
    args = provider.check_args(list(job['args']))
    if _ledger_digest(args, job['prompt']) != job['digest']:
        raise SubscriptionReviewError('CHANGED', '보낼 내용이 바뀌었습니다. 다시 준비하세요.')
    env = provider.environment(os.environ if environ is None else environ)
    exe = _resolve(provider, env, which)
    with tempfile.TemporaryDirectory(prefix='aiblog-review-') as empty:
        try:
            status = runner([exe, *provider.check_args(steps['login_args']())], env=env, cwd=empty,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=LOGIN_TIMEOUT)
            steps['login_ok'](status.stdout[:MAX_STDOUT].decode('utf-8', 'replace'))
        except ProviderError as error:
            raise SubscriptionReviewError(error.code, str(error)) from None
        except (OSError, subprocess.SubprocessError):
            raise SubscriptionReviewError('LOGIN_UNKNOWN', 'Claude 로그인 상태를 확인하지 못해 실행하지 않았습니다.') from None
        if cancelled():
            raise SubscriptionReviewError('CANCELLED', '보내기 전에 멈췄습니다.')
        try:
            path = ledger or usage.ledger_path(provider)
            usage.ensure(path)
            usage.reserve(path, provider, request_id=consent_id, digest=job['digest'],
                          sentences=job['summary']['sentences'])
        except usage.UsageError as error:
            raise SubscriptionReviewError('USAGE', str(error)) from None

        def fail(code, message, state):
            try:
                usage.settle(path, consent_id, state)
            except usage.UsageError:
                pass
            return SubscriptionReviewError(code, message)

        if cancelled():
            raise fail('CANCELLED', '보내기 전에 멈췄습니다.', 'failed')
        try:
            done = runner([exe, *args], input=job['prompt'], env=env, cwd=empty, capture_output=True,
                          timeout=steps['timeout'])
        except subprocess.TimeoutExpired:
            raise fail('TIMEOUT', f'{steps["timeout"]}초 안에 답이 오지 않아 중단했습니다(처리 여부 불명).', 'uncertain') from None
        except (OSError, subprocess.SubprocessError):
            raise fail('RUN_FAILED', 'claude 프로그램을 실행하지 못했습니다.', 'uncertain') from None
        if len(done.stdout or b'') > MAX_STDOUT:
            raise fail('OUTPUT_LIMIT', 'Claude 응답이 너무 커서 사용하지 않습니다.', 'invalid_result')
        try:
            text = steps['extract']((done.stdout or b'').decode('utf-8'))
            _sensitive(_response_scan(text), stage='response_safety', public=True, contacts=True)
            result = _check(text, job)
        except ProviderError as error:
            raise fail(error.code, str(error), 'invalid_result' if error.code in UNUSABLE_ANSWER else 'failed') from None
        except SemanticReviewError as error:
            raise fail(*_unusable(error), 'invalid_result') from None
        except Exception:
            raise fail('RESULT_UNKNOWN', 'AI 답을 검사하지 못해 버렸습니다.', 'invalid_result') from None
        try:
            usage.settle(path, consent_id, 'completed')
        except usage.UsageError as error:
            raise SubscriptionReviewError('USAGE', str(error)) from None
        return result


def store(state, provider, job, result):
    """검사를 통과한 결과를 문장별 의견으로 정리해 세션에만 둔다. 확인이 필요한 문장 ID를 돌려준다."""
    data = opinions(state, provider)
    dropped = result.get('dropped', {})
    claims = {c['sentence_id']: c for c in job['prepared']['input']['claims'] if c['sentence_id'] not in dropped}
    if job['kind'] == RIVALS:
        # 문장 판정(verdict)에는 넣지 않는다. '자료 간 상충' 칸에서만 쓴다.
        data['rivals'] = {**data['rivals'], **{(row['sentence_id'], row['candidate_id']): dict(
            outcome=row['outcome'], reason=row['reason']) for row in result['ai_result']['assessments']}}
        data['rivals_failed'] |= {pair for pair in _pairs_of(job) if pair[0] in dropped}
        return []
    data['failed'].update(dropped)
    items = dict(data['items'])
    for sid, claim in claims.items():
        candidates = {c['candidate_id']: c for c in claim['candidates']}
        entries = []
        for assessment in result['ai_result']['assessments']:
            if assessment['sentence_id'] != sid:
                continue
            candidate = candidates[assessment['candidate_id']]
            entries.append(dict(candidate_id=assessment['candidate_id'], outcome=assessment['outcome'], reason=assessment['reason'],
                                missing=list(assessment['missing_dimensions']), source_title=candidate['source_title'],
                                quotes=[q['text'] for q in assessment['citations']]))
        conflicts = [r['reason'] for r in result['ai_result']['source_relations']
                     if r['sentence_id'] == sid and r['content_relation'] == 'potential_conflict']
        items[sid] = dict(entries=entries, conflicts=conflicts,
                          at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    data['items'] = items
    return [sid for sid in claims if verdict(items[sid])['attention']]


def _pairs_of(job):
    return {(claim['sentence_id'], c['candidate_id']) for claim in job['prepared']['input']['claims'] for c in claim['candidates']}


def passage_opinions(state):
    """지금 원고·자료에 대한 AI 의견을 구절별로 {(sentence_id, candidate_id): {outcome, reason}}. 꺼져 있으면 빈 값."""
    provider = active_provider()
    if provider is None:
        return {}
    data = opinions(state, provider)
    return {**{(sid, e['candidate_id']): e for sid, item in data['items'].items() for e in item['entries']}, **data['rivals']}


def reported_conflicts(state):
    """AI가 근거 구절끼리 내용이 다를 수 있다고 한 문장 ID."""
    provider = active_provider()
    return {sid for sid, item in opinions(state, provider)['items'].items() if item['conflicts']} if provider else set()


# 문장별 대표 의견 규칙 (화면에는 '확인 필요'와 '문제를 찾지 못함' 두 가지만 보인다)
# 1. 자료 간 충돌 가능성 또는 불일치 구절이 하나라도 있으면 → 확인 필요 (다른 구절이 일치여도).
# 2. 빠진 조건을 지적한 구절이 하나라도 있으면 → 확인 필요 (다른 구절이 일치여도. 12/26부터: 통과한 문장은 사람이 하나씩
#    보지 않을 수 있으므로 12/13의 '참고로만 적기'보다 엄격하게 한다).
# 3. 일치 구절이 하나라도 있으면 → 문제를 찾지 못함. 다른 구절의 근거 부족·판단 불가는 그 구절이 덜 관련된 것일 뿐이다.
# 4. 일치 구절이 없으면 → 확인 필요. 사유는 근거 부족 > 판단 불가 순. 의견이 하나도 없으면 판단 불가로 본다.
ATTENTION_REASONS = {
    'contradicts_in_context': '원문과 다르게 읽힐 수 있음',
    'omits_qualifications': '조건·범위가 빠졌을 수 있음',
    'insufficient_evidence': '원문 근거가 부족함',
    'undetermined': 'AI가 판단하지 못함',
}
ORDER = (('omits_qualifications', True), ('supports_in_context', False), ('insufficient_evidence', True),
         ('undetermined', True))


def verdict(item):
    """문장 하나의 대표 의견. attention(확인 필요 여부), outcome(대표 평가), shown(근거로 보여 줄 의견들)."""
    by = lambda name: [e for e in item['entries'] if e['outcome'] == name]
    contradicts = by('contradicts_in_context')
    if contradicts or item['conflicts']:
        return dict(attention=True, outcome='contradicts_in_context' if contradicts else 'conflict', shown=contradicts)
    for name, attention in ORDER:
        if by(name):
            return dict(attention=attention, outcome=name, shown=by(name))
    return dict(attention=True, outcome='undetermined', shown=[])


def _missing(entries):
    names = []
    for entry in entries:
        names += [m for m in entry['missing'] if m not in names]
    return ', '.join(DIMENSION_LABELS.get(m, m) for m in names)


MAX_QUOTE = 80  # 이유 옆에 보일 인용 길이. 나머지는 원문 칸과 "자세히 보기"에서 본다
Note = namedtuple('Note', 'title detail')  # title은 앱의 고정 문구, detail은 AI·원고·원문의 글(꾸밈 없이 보여야 한다)


def attention_note(item):
    """확인 필요 문장에 보일 이유. 확인이 필요 없으면 None."""
    v = verdict(item)
    if not v['attention']:
        return None
    reasons = []
    if v['outcome'] in ATTENTION_REASONS:
        missing = _missing(v['shown'])
        reasons.append(ATTENTION_REASONS[v['outcome']] + (f' (빠진 것: {missing})' if missing else ''))
    if item['conflicts']:
        reasons.append('자료끼리 내용이 다를 수 있음')
    several = len({entry['source_title'] for entry in v['shown']}) > 1
    first = {entry['reason']: entry for entry in reversed(v['shown'])}  # 같은 말을 구절마다 되풀이하지 않는다
    lines = [f'· {entry["source_title"] + ": " if several else ""}{entry["reason"]}{_quote(entry)}'
             for entry in v['shown'] if first[entry['reason']] is entry]
    lines += ['· 자료 간 차이: ' + reason for reason in item['conflicts']]
    return Note('AI 확인 필요 · ' + ' · '.join(reasons), '\n'.join(lines))


def _quote(entry):
    text = ' / '.join(' '.join(quote.split()) for quote in entry['quotes'])
    return f' (원문: ‘{text if len(text) <= MAX_QUOTE else text[:MAX_QUOTE] + "…"}’)' if text else ''


# ---------------------------------------------------------------- 화면 (간편 검수 안에서만 쓴다)

def _start(state, rows, judged, root, provider, digests, asked=()):
    """버튼 콜백. 화면에 보인 요청과 지금 다시 만든 요청이 똑같을 때만 보낼 목록에 올린다."""
    state.pop(MESSAGE, None)
    state.pop(JOBS, None)
    if state.get(QUEUE):
        return
    try:
        jobs, _ = prepare(state, rows, root, provider, judged, asked)
        if not jobs or [job['digest'] for job in jobs] != digests:
            raise SubscriptionReviewError('CHANGED', '화면을 연 뒤 원고·자료가 바뀌어 보내지 않았습니다. 보낼 내용을 다시 보고 누르세요.')
    except (SubscriptionReviewError, ProviderError) as error:
        state[MESSAGE] = ('error', str(error))
        return
    state[QUEUE] = dict(identity=identity(state, provider), visit=state.get(VISIT), consent=str(uuid.uuid4()),
                        jobs=jobs, runs=len(jobs), total=sum(map(_size, jobs)), done=0, lost=0, run=None, stop=None,
                        lock=threading.Lock())


def _size(job):
    """새로 대조하는 문장 수. 상충 의심 구절만 묻는 묶음은 0."""
    return job['summary']['sentences'] if job['kind'] == SENTENCES else 0


class _Run:
    """묶음 하나의 실행. 세션(state)을 만지지 않고 답을 여기에만 담는다.

    Streamlit은 세션을 읽는 순간에도 화면 실행을 끊을 수 있다. 화면 쪽에서 직접 돌리면 도는 동안 누른 버튼 하나에 받은 답을 잃는다."""

    def __init__(self, job, consent_id):
        self.job, self.result, self.error, self.cancelled = job, None, None, threading.Event()
        self._thread = threading.Thread(target=self._work, args=(consent_id,), daemon=True)
        self._thread.start()

    def _work(self, consent_id):
        try:
            self.result = execute(self.job, consent_id, cancelled=self.cancelled.is_set)
        except (SubscriptionReviewError, ProviderError) as error:
            self.error = (error.code, str(error))
        except Exception:  # 예상 밖 오류의 내용은 화면에 옮기지 않는다
            self.error = ('UNEXPECTED', 'AI 대조 중 예상하지 못한 오류가 났습니다.')

    def running(self):
        return self._thread.is_alive()


def _stop(queue, kind, message):
    """남은 묶음을 보내지 않는다. 도는 묶음은 아직 원고를 보내기 전이면 멈추고, 이미 보냈으면 답을 기다린다."""
    queue['stop'] = queue['stop'] or (kind, message)
    if queue['run'] is not None:
        queue['run'].cancelled.set()


def _cancel(state):
    queue = state.get(QUEUE)
    if queue:
        _stop(queue, 'info', '멈췄습니다.')


def _collect(state, provider, queue, forget):
    """끝난 묶음의 답을 정리한다. 중간에 끊겨 다시 불려도 결과가 같도록, 세션에 다 적은 뒤에 queue를 바꾼다."""
    run = queue['run']
    code, message = run.error or ('', '')
    if not code:
        for sentence_id in store(state, provider, run.job, run.result):
            forget(sentence_id)
    elif code in UNUSABLE_ANSWER and run.job['kind'] == RIVALS:
        opinions(state, provider)['rivals_failed'] |= _pairs_of(run.job)
    elif code in UNUSABLE_ANSWER:
        opinions(state, provider)['failed'].update(
            (claim['sentence_id'], message) for claim in run.job['prepared']['input']['claims'])
    else:
        _stop(queue, 'error', message)
        queue['lost'] = _size(run.job)
    queue['done'] += _size(run.job)
    queue['run'] = None


def _advance(state, provider, forget):
    """화면을 그릴 때마다 부른다. 기다릴 묶음이 있으면 True.

    끝난 묶음의 답을 정리하고 다음 묶음을 시작한다. 같은 묶음은 결과와 상관없이 다시 보내지 않는다.
    끊긴 이전 화면 실행이 아직 여기를 지나고 있을 수 있어 잠그고 하나씩 지나간다."""
    queue = state.get(QUEUE)
    if queue is None:
        return False
    with queue['lock']:
        if state.get(QUEUE) is not queue:
            return False
        same = queue['identity'] == identity(state, provider)
        if not same:
            _stop(queue, 'info', '원고나 자료가 바뀌어 멈췄습니다. 그 전에 받은 AI 의견은 쓰지 않습니다.')
        elif queue['visit'] != state.get(VISIT):
            _stop(queue, 'info', '다른 화면으로 옮겨서 멈췄습니다.')
        if queue['run'] is not None:
            if queue['run'].running():
                return True
            if same:
                _collect(state, provider, queue, forget)
            queue['run'] = None
        if queue['jobs'] and not queue['stop']:
            job = queue['jobs'].pop(0)
            queue['run'] = _Run(job, f'{queue["consent"]}-{queue["runs"] - len(queue["jobs"])}')
            return True
        if queue['stop']:
            kind, message = queue['stop']
            left = queue['lost'] + sum(map(_size, queue['jobs'])) if same else 0
            state[MESSAGE] = (kind, message + (
                f' AI 의견이 없는 문장이 {left}개 남았습니다. 직접 보거나 아래 버튼을 다시 누르세요.' if left else ''))
        state.pop(QUEUE, None)
        return False


def _render_progress(state, guard):
    import streamlit as st

    queue = state[QUEUE]
    run = queue['run']
    first, last = queue['done'] + 1, queue['done'] + _size(run.job)
    if queue['stop']:
        st.info('멈추는 중입니다. 이미 보낸 문장의 답이 오면 끝납니다.')
    else:
        ran = queue['runs'] - len(queue['jobs']) - 1
        st.progress(ran / queue['runs'], text='Claude가 자료끼리 다르게 말하는 곳이 있는지 보고 있습니다' if run.job['kind'] == RIVALS else
                    f'Claude가 원문과 대조하고 있습니다 · {queue["total"]}문장 중 {first}~{last}번째')
        st.caption('끝날 때까지 이 화면에 그대로 두세요. 다른 화면으로 옮기면 남은 문장은 보내지 않습니다.')
        st.button('그만하기', key='subscription_cancel', on_click=guard(_cancel, state))

    @st.fragment(run_every=1)
    def wait():
        if not run.running():
            st.rerun()
    wait()


def render_panel(state, rows, judged, root, *, guard, forget, asked=()):
    """② 문장별 대조 위의 'AI에 검수 맡기기' 칸. 공급자가 꺼져 있으면 아무것도 그리지 않는다. 대조가 도는 중이면 True.

    judged는 보내지 않을 문장 ID(이미 판정함), forget(sentence_id)는 AI가 뒤늦게 의심한 문장의 '일치'를 지우는 함수,
    asked는 함께 물어볼 상충 의심 구절이다."""
    provider = active_provider()
    if provider is None or not rows:
        return False
    import streamlit as st
    from workspace_ui import action_button

    data = opinions(state, provider)
    with st.container(border=True):
        st.markdown('**AI에 검수 맡기기**')
        if _advance(state, provider, forget):
            _render_progress(state, guard)
            return True
        message = state.get(MESSAGE)
        if message:
            getattr(st, message[0])(message[1])
        try:
            jobs, skipped = _cached_jobs(state, rows, root, provider, judged, asked)
        except (SubscriptionReviewError, ProviderError) as error:
            st.warning(str(error))
            return False
        numbers = {r['sentence']['sentence_id']: r['number'] for r in rows}
        unseen = {**skipped, **{sid: why for sid, why in data['failed'].items() if sid not in judged}}
        if data['items']:
            st.caption(f'Claude가 문장 {len(data["items"])}개를 원문과 대조했습니다.')
        if jobs:
            total = sum(map(_size, jobs))
            sources = {sid for job in jobs for sid in job['summary']['sources']}
            chars = sum(job['summary']['chars'] for job in jobs)
            again = '아직 AI가 보지 않은 ' if data['items'] or data['failed'] else ''
            sentences = {claim['sentence_id'] for job in jobs for claim in job['prepared']['input']['claims']}
            rivals = any(job['kind'] == RIVALS for job in jobs)
            st.markdown((f'{again}문장 {total}개를 Claude가 원문과 대조합니다' + (', 자료끼리 다르게 말하는 곳도 함께 봅니다' if rivals else '')
                         + '. AI가 짚은 것만 직접 보고, 나머지는 버튼 한 번으로 처리합니다.') if total else
                        '자료끼리 다르게 말하는 곳이 있는지 Claude가 봅니다. AI가 짚은 것만 직접 보면 됩니다.')
            st.caption(f'누르면 받는 곳({provider.recipient})으로 원고 문장 {len(sentences)}개와 그 앞의 원고, 공개 자료 {len(sources)}건의 구절을 보냅니다'
                       f'({chars:,}자). 내 구독 사용량을 {len(jobs)}번 쓰고 {_duration(len(jobs))} 걸립니다.')
            with st.expander('보낼 내용 전체 보기'):
                st.caption('원고 문장과 그 앞의 원고, 원문 구절')
                st.json([job['sent'] for job in jobs], expanded=False)
                st.caption('함께 보내는 지시문')
                st.text(instructions(RIVALS if rivals else SENTENCES))
            action_button(st.button, RUN_LABEL, key='subscription_run', type='secondary' if data['items'] else 'primary',
                          on_click=_start, args=(state, rows, judged, root, provider, [job['digest'] for job in jobs], asked))
        elif not data['items']:
            st.caption('AI에 보낼 문장이 없습니다. 이미 판정했거나 보낼 수 없는 문장뿐입니다.')
        grouped = {}
        for sid, why in unseen.items():
            if sid in numbers:
                grouped.setdefault(why.rstrip('.'), []).append(numbers[sid])
        if grouped:
            st.caption('AI 의견이 없어 직접 볼 문장 · ' + ' / '.join(
                '문장 ' + '·'.join(map(str, sorted(found))) + f'({why})' for why, found in grouped.items()))
    return False


def _duration(runs):
    seconds = runs * SECONDS_PER_RUN
    return f'{seconds}초쯤' if seconds < 60 else f'{-(-seconds // 60)}분쯤'
