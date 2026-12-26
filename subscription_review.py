"""구독 AI(공식 CLI)로 문장-근거 대조 '의견'을 받는 경로. 판정은 하지 않는다(assisted_review·simple_review 참고).

규칙(설계 문서 'AI 근거 검토 자동화 설계 조사', 12/26 koj 선택 "AI 통과분은 한 번에"):
- 실행 파일이 AIBLOG_SUBSCRIPTION_REVIEW=<공급자 키>를 넣었을 때만 켜진다. 화면을 여는 것만으로는 아무것도 보내지 않는다.
- 버튼 1번(동의 1번) = 화면에 보인 문장 전체. 문장 3개씩 나눠 차례로 CLI를 실행하고, 실행마다 원장에 1건씩 남긴다.
  같은 묶음을 다시 보내지 않는다. 다른 AI·API 키로의 자동 전환 없음.
  로그인·한도·시간 초과·실행 오류면 남은 묶음도 멈춘다. 답의 형식·인용이 틀린 묶음만 버리고 다음 묶음으로 넘어간다.
  다른 화면으로 옮기거나 원고·자료가 바뀌면 남은 묶음은 보내지 않는다.
- 실행 전: 공급자 목록(코드 고정)·약관 상태 확인 → API 키 등 환경변수 제거(허용 목록) → 로그인 방식이
  구독 로그인인지 확인 → 원장 1건 예약. 하나라도 어긋나면 실행하지 않는다.
- 보내는 것: 공개 HTTPS로 수집했고 원본 추적이 '변경 없음'인 등록 자료의 구절과 앞뒤 120자, 원고 문장, 제목.
  직접 붙여 넣은 자료·참고 메모·연락처가 들어간 문맥은 보내지 않는다.
- 결과는 기존 parse_response로 검사(인용한 글자가 보낸 원문에 그대로 있어야 하고 하나라도 틀리면 그 묶음 전체 거부).
- 의견은 세션에만 있고 원고·제목·자료가 바뀌면 지워진다.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

from case_evidence import cited_sources
from claim_review import review_claims
from gemini_operating import _response_scan, _sensitive, _verify_public
from gemini_wire import semantic_envelope
from manual_sources import revision
from review_providers import RUNNERS, ProviderError, get
from semantic_review import (INSTRUCTIONS, SemanticReviewError, SemanticSourceError, build_request, parse_response,
                             response_schema)
import subscription_usage as usage
from workspace_ui import VISIT

ENV_SWITCH = 'AIBLOG_SUBSCRIPTION_REVIEW'
MAX_SENTENCES, MAX_CANDIDATES = 3, 3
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
                 ' 구절이 문장과 다른 말을 하면 contradicts_in_context, 구절에 적힌 조건·범위·예외가 문장에서 빠져 독자가 틀리게 이해할 수 있으면 '
                 'omits_qualifications, 구절이 문장의 주장을 다루지 않으면 insufficient_evidence를 쓰세요.'
                 ' missing_dimensions는 outcome이 omits_qualifications일 때만 채우고, 다른 outcome에서는 빈 배열로 두세요.'
                 ' 인용은 context.text에서 글자·띄어쓰기를 그대로 옮기세요. reason은 중학생도 알 수 있는 짧은 한국어로 쓰세요.'
                 ' 응답은 지정된 JSON 형식 하나로만 하세요. 도구를 사용하지 마세요.')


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
    """현재 원고·자료·공급자에 맞는 AI 의견만. 하나라도 바뀌면 지운다. failed는 답을 받았지만 버린 문장과 이유."""
    data = state.get(OPINIONS)
    current = identity(state, provider)
    if not isinstance(data, dict) or data.get('identity') != current:
        data = dict(identity=current, items={}, failed={})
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


def plan(state, rows, review, root):
    """보낼 문장과 후보(문장당 최대 3개). ({sentence_id: [candidate_id]}, 못 보내는 문장 {sentence_id: 이유})."""
    sources = {row['source_id']: row for row in state.get('manual_sources', [])}
    public = {sid: _public(root, row) for sid, row in sources.items()}
    by_id = {s['sentence_id']: s for s in review['sentences']}
    selections, skipped = {}, {}
    for row in rows:
        sid = row['sentence']['sentence_id']
        sentence = by_id.get(sid)
        if sentence is None or not sentence['candidates']:
            skipped[sid] = '비교할 원문 구절을 찾지 못함'
            continue
        chosen = []
        # 앱이 고른 근거를 먼저, 그다음 문장이 인용한 자료의 구절을 보낸다. 사람이 화면에서 보는 구절을 AI도 보게 한다.
        cited = cited_sources(sentence['text'])
        of_cited = lambda r: not cited or r['candidate']['source_id'].casefold() in cited
        order = lambda r: (r['candidate']['candidate_id'] != row['selected'], not of_cited(r))
        for record in sorted(sentence['candidates'], key=order):
            candidate = record['candidate']
            if record['source_link'] != {'status': 'linked'} or not public.get(candidate['source_id']):
                continue
            text = sources[candidate['source_id']]['text']
            window = text[max(0, candidate['start'] - 120):candidate['end'] + 120]
            if not _safe_text(' '.join((sentence['text'], candidate['title'], candidate['excerpt'], window))):
                continue
            chosen.append(record)
            if len(chosen) == MAX_CANDIDATES:
                break
        if not chosen:
            skipped[sid] = '앱이 수집한 공개 자료가 아니거나 연락처 등이 들어 있어 보낼 수 없음'
        elif not any(map(of_cited, chosen)):  # 다른 자료만 보내면 AI가 동의해도 근거가 되지 않는다
            skipped[sid] = '문장이 인용한 자료에서 보낼 수 있는 구절을 찾지 못함'
        else:
            selections[sid] = [r['candidate']['candidate_id'] for r in chosen]
    return selections, skipped


def _ledger_digest(args, prompt):
    return sha256(json.dumps([args, prompt.decode('utf-8')], ensure_ascii=False).encode('utf-8')).hexdigest()


def _job(review, state, selections, root, provider):
    """문장 최대 3개짜리 요청 하나(로컬 계산만). 보낼 수 없으면 SubscriptionReviewError."""
    draft, title, sources = state.get('draft', ''), state.get('draft_title', ''), state.get('manual_sources', [])
    ids = {cid for values in selections.values() for cid in values}
    candidates = {r['candidate']['candidate_id']: r['candidate'] for s in review['sentences'] for r in s['candidates']}
    chosen_sources = {candidates[cid]['source_id'] for cid in ids}
    try:
        _verify_public(root, [row for row in sources if row['source_id'] in chosen_sources])
        prepared = build_request(review, draft, sources, title, selections=selections, model=provider.request_model,
                                 context_radius=120, provenance=dict.fromkeys(chosen_sources, 'unchanged'))
        _sensitive(json.dumps(prepared['input'], ensure_ascii=False), public=True, contacts=True)
    except SemanticReviewError:
        raise SubscriptionReviewError('REQUEST', '대조 요청을 만들지 못함(보낼 글이 너무 긺)') from None
    except Exception:
        raise SubscriptionReviewError('NOT_PUBLIC', '공개 자료 확인 또는 민감정보 검사를 통과하지 못함') from None
    runner = RUNNERS[provider.key]
    args = provider.check_args(runner['run_args'](response_schema(), INSTRUCTIONS + SYSTEM_SUFFIX))
    prompt = json.dumps(prepared['input'], ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    summary = dict(sentences=len(prepared['input']['claims']), sources=sorted(chosen_sources),
                   chars=len(prompt.decode('utf-8')))
    return dict(prepared=prepared, args=args, prompt=prompt, digest=_ledger_digest(args, prompt),
                provider=provider.key, summary=summary)


def prepare(state, rows, root, provider, judged=()):
    """아직 판정하지 않았고 AI도 보지 않은 문장 전체를 3개씩 나눈 요청들. (요청 목록, 못 보내는 문장).

    rows는 간편 검수의 사실 문장 줄(simple_review.fact_rows), judged는 이미 판정한 문장 ID. 로컬 계산만, 외부 호출 없음."""
    data = opinions(state, provider)
    rows = [row for row in rows if (sid := row['sentence']['sentence_id']) not in judged
            and sid not in data['items'] and sid not in data['failed']]
    if not rows:
        return [], {}
    try:
        review = review_claims(state.get('draft', ''), state.get('manual_sources', []), state.get('draft_title', ''))
    except Exception:
        raise SubscriptionReviewError('LOCAL_REVIEW', '근거 후보를 다시 계산하지 못해 AI에 맡길 수 없습니다(원고·자료가 너무 길 수 있음). '
                                                      '문장마다 직접 확인하세요.') from None
    selections, skipped = plan(state, rows, review, root)
    entries, jobs = list(selections.items()), []
    for start in range(0, len(entries), MAX_SENTENCES):
        part = dict(entries[start:start + MAX_SENTENCES])
        try:
            jobs.append(_job(review, state, part, root, provider))
        except SubscriptionReviewError as error:
            skipped.update(dict.fromkeys(part, str(error)))
    return jobs, skipped


def _cached_jobs(state, rows, root, provider, judged):
    """화면을 다시 그릴 때마다 요청을 새로 만들지 않도록 둔다. 보내기 직전에는 항상 새로 만들어 비교한다(_start)."""
    data = opinions(state, provider)
    key = [data['identity'], [r['sentence']['sentence_id'] for r in rows], [r['selected'] for r in rows],
           sorted(judged), sorted(data['items']), sorted(data['failed'])]
    cached = state.get(JOBS)
    if not cached or cached['key'] != key:
        jobs, skipped = prepare(state, rows, root, provider, judged)
        cached = state[JOBS] = dict(key=key, jobs=jobs, skipped=skipped)
    return cached['jobs'], cached['skipped']


def _resolve(provider, env, which):
    # Windows는 현재 폴더(앱 폴더)의 같은 이름 파일을 먼저 찾는다. 앱 폴더에 놓인 파일은 실행하지 않는다.
    found = which(provider.executable, path=env.get('PATH'))
    if found and Path(found).resolve().parent == Path.cwd().resolve():
        found = None
    if not found and os.name == 'nt' and env.get('USERPROFILE'):
        # 공식 Windows 설치 위치(code.claude.com/docs/en/setup). PATH에 없는 경우가 있다.
        official = Path(env['USERPROFILE']) / '.local' / 'bin' / (provider.executable + '.exe')
        found = str(official) if official.is_file() else None
    if not found:
        raise SubscriptionReviewError('NOT_INSTALLED', 'claude 프로그램을 찾지 못했습니다. 이 PC에 Claude Code가 설치되어 있는지 확인하세요.')
    if os.name == 'nt' and Path(found).suffix.lower() != '.exe':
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


def execute(job, consent_id, *, runner=subprocess.run, which=shutil.which, environ=None, ledger=None):
    """동의 1번에 CLI 실행 1번. 실패하면 SubscriptionReviewError(자동 재시도·전환 없음)."""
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
            result = parse_response(semantic_envelope(_locate_quotes(text, job['prepared'])), job['prepared'])
        except ProviderError as error:
            raise fail(error.code, str(error), 'invalid_result' if error.code in UNUSABLE_ANSWER else 'failed') from None
        except SemanticSourceError:
            raise fail('CITATION', 'AI가 인용한 글자가 보낸 원문에 그대로 있지 않아 답을 버렸습니다.', 'invalid_result') from None
        except SemanticReviewError:
            raise fail('RESULT_SCHEMA', 'AI 답의 형식이 규칙과 맞지 않아 답을 버렸습니다.', 'invalid_result') from None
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
    claims = {c['sentence_id']: c for c in job['prepared']['input']['claims']}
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


def attention_text(item):
    """확인 필요 문장 아래에 보일 글. 확인이 필요 없으면 ''."""
    v = verdict(item)
    if not v['attention']:
        return ''
    reasons = []
    if v['outcome'] in ATTENTION_REASONS:
        missing = _missing(v['shown'])
        reasons.append(ATTENTION_REASONS[v['outcome']] + (f' (빠진 것: {missing})' if missing else ''))
    if item['conflicts']:
        reasons.append('자료끼리 내용이 다를 수 있음')
    lines = ['AI 확인 필요 · ' + ' · '.join(reasons)]
    lines += [f'· {entry["source_title"]}: {entry["reason"]}' + _quote(entry) for entry in v['shown']]
    lines += ['· 자료 간 차이: ' + reason for reason in item['conflicts']]
    return '\n\n'.join(lines)


def _quote(entry):
    return (' · 원문: ‘' + ' / '.join(' '.join(quote.split()) for quote in entry['quotes']) + '’') if entry['quotes'] else ''


# ---------------------------------------------------------------- 화면 (간편 검수 안에서만 쓴다)

def _start(state, rows, judged, root, provider, digests):
    """버튼 콜백. 화면에 보인 요청과 지금 다시 만든 요청이 똑같을 때만 보낼 목록에 올린다."""
    state.pop(MESSAGE, None)
    state.pop(JOBS, None)
    if state.get(QUEUE):
        return
    try:
        jobs, _ = prepare(state, rows, root, provider, judged)
        if not jobs or [job['digest'] for job in jobs] != digests:
            raise SubscriptionReviewError('CHANGED', '화면을 연 뒤 원고·자료가 바뀌어 보내지 않았습니다. 보낼 내용을 다시 보고 누르세요.')
    except (SubscriptionReviewError, ProviderError) as error:
        state[MESSAGE] = ('error', str(error))
        return
    state[QUEUE] = dict(identity=identity(state, provider), visit=state.get(VISIT), consent=str(uuid.uuid4()),
                        jobs=jobs, runs=len(jobs), total=sum(job['summary']['sentences'] for job in jobs), done=0)


def _left(queue):
    return sum(job['summary']['sentences'] for job in queue['jobs'])


def _advance(state, provider, forget):
    """보낼 목록의 다음 묶음 하나를 실행하고 결과를 둔다. 실행 중에는 화면 함수(st)를 부르지 않는다(중간에 끊기지 않게)."""
    queue = state[QUEUE]
    job = queue['jobs'].pop(0)  # 결과와 상관없이 같은 묶음을 다시 보내지 않는다
    data = opinions(state, provider)
    try:
        result = execute(job, f'{queue["consent"]}-{queue["runs"] - len(queue["jobs"])}')
        flagged = store(state, provider, job, result)
    except (SubscriptionReviewError, ProviderError) as error:
        if error.code in UNUSABLE_ANSWER:
            data['failed'].update((claim['sentence_id'], str(error)) for claim in job['prepared']['input']['claims'])
        else:
            _stop(state, 'error', str(error), job['summary']['sentences'])
            return
    except Exception:  # 예상 밖 오류의 내용은 화면에 옮기지 않는다
        _stop(state, 'error', 'AI 대조 중 예상하지 못한 오류가 났습니다.', job['summary']['sentences'])
        return
    else:
        for sentence_id in flagged:
            forget(sentence_id)
    queue['done'] += job['summary']['sentences']
    if not queue['jobs']:
        state.pop(QUEUE, None)


def _stop(state, kind, message, unsent=0):
    queue = state.pop(QUEUE)
    left = _left(queue) + unsent
    state[MESSAGE] = (kind, message + (f' AI 의견이 없는 문장이 {left}개 남았습니다. 직접 보거나 아래 버튼을 다시 누르세요.' if left else ''))


def _cancel(state):
    if state.get(QUEUE):
        _stop(state, 'info', '멈췄습니다.')


def _run_queue(state, provider, guard, forget):
    """진행 표시를 그리고 묶음 하나를 보낸 뒤 화면을 다시 그린다. 보낼 목록이 없거나 무효면 그냥 돌아간다."""
    import streamlit as st
    from workspace_ui import action_button

    queue = state.get(QUEUE)
    if queue is None:
        return
    if queue['identity'] != identity(state, provider) or queue['visit'] != state.get(VISIT):
        _stop(state, 'info', '다른 화면으로 옮겼거나 원고·자료가 바뀌었습니다.')
        return
    first, last = queue['done'] + 1, queue['done'] + queue['jobs'][0]['summary']['sentences']
    st.progress(queue['done'] / queue['total'], text=f'Claude가 원문과 대조하고 있습니다 · {queue["total"]}문장 중 {first}~{last}번째')
    st.caption('끝날 때까지 이 화면에 그대로 두세요. 다른 화면으로 옮기면 남은 문장은 보내지 않습니다.')
    action_button(st.button, '그만하기', key='subscription_cancel', on_click=guard(_cancel, state))
    _advance(state, provider, forget)
    st.rerun()


def render_panel(state, rows, judged, root, *, guard, forget):
    """② 문장별 대조 위의 'AI에 검수 맡기기' 칸. 공급자가 꺼져 있으면 아무것도 그리지 않는다.

    judged는 이미 판정한 문장 ID, forget(sentence_id)는 AI가 뒤늦게 의심한 문장의 '일치'를 지우는 함수다."""
    provider = active_provider()
    if provider is None or not rows:
        return
    import streamlit as st
    from workspace_ui import action_button

    data = opinions(state, provider)
    with st.container(border=True):
        st.markdown('**AI에 검수 맡기기**')
        _run_queue(state, provider, guard, forget)
        message = state.get(MESSAGE)
        if message:
            getattr(st, message[0])(message[1])
        try:
            jobs, skipped = _cached_jobs(state, rows, root, provider, judged)
        except (SubscriptionReviewError, ProviderError) as error:
            st.warning(str(error))
            return
        numbers = {r['sentence']['sentence_id']: r['number'] for r in rows}
        unseen = {**skipped, **{sid: why for sid, why in data['failed'].items() if sid not in judged}}
        if data['items']:
            flagged = sum(verdict(item)['attention'] for item in data['items'].values())
            st.caption(f'Claude가 문장 {len(data["items"])}개를 원문과 대조했습니다 · 확인 필요 {flagged}개')
        if jobs:
            total = sum(job['summary']['sentences'] for job in jobs)
            sources = {sid for job in jobs for sid in job['summary']['sources']}
            chars = sum(job['summary']['chars'] for job in jobs)
            again = '아직 AI가 보지 않은 ' if data['items'] or data['failed'] else ''
            st.markdown(f'{again}문장 {total}개를 Claude가 원문과 대조합니다. AI가 짚은 문장만 직접 보고, 나머지는 버튼 한 번으로 "일치" 처리합니다.')
            st.caption(f'누르면 받는 곳({provider.recipient})으로 원고 문장 {total}개와 공개 자료 {len(sources)}건의 구절을 보냅니다'
                       f'({chars:,}자). 내 구독 사용량을 {len(jobs)}번 쓰고 {_duration(len(jobs))} 걸립니다.')
            with st.expander('보낼 내용 전체 보기'):
                st.json([job['prepared']['input'] for job in jobs], expanded=False)
            action_button(st.button, RUN_LABEL, key='subscription_run', type='secondary' if data['items'] else 'primary',
                          on_click=_start, args=(state, rows, judged, root, provider, [job['digest'] for job in jobs]))
        elif not data['items']:
            st.caption('AI에 보낼 문장이 없습니다. 이미 판정했거나 보낼 수 없는 문장뿐입니다.')
        grouped = {}
        for sid, why in unseen.items():
            if sid in numbers:
                grouped.setdefault(why.rstrip('.'), []).append(numbers[sid])
        if grouped:
            st.caption('AI 의견이 없어 직접 볼 문장 · ' + ' / '.join(
                '문장 ' + '·'.join(map(str, sorted(found))) + f'({why})' for why, found in grouped.items()))


def _duration(runs):
    seconds = runs * SECONDS_PER_RUN
    return f'{seconds}초쯤' if seconds < 60 else f'{-(-seconds // 60)}분쯤'
