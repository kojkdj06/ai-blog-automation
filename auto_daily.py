"""하루 1편 자동 초안 실행기: 화면 없는 실행 흐름과 자동 점검 기준. 실제 단계는 auto_steps.py.

흐름: 주제 대기열에서 1개 → 자료 찾기 → 원문 수집 → 원고 생성 → 근거 후보·자동 연결(로컬) → 자동 점검.
Claude 구독 대조는 무인 실행에서 하지 않는다(2026-12-13 사용자 결정). 사람이 앱 4단계의 AI 검수
버튼으로만 실행한다. 그래서 steps에 review가 있어도 부르지 않는다.
외부로 나가는 일(검색·수집·원고)은 모두 넘겨받은 `steps` 객체로만 한다. --demo는 가상 단계(DemoSteps),
--run은 실제 단계(auto_steps.RealSteps)이며 --run은 자동 초안 실행 파일(scripts/Start-AIBlog-AutoDaily.ps1)이
키·네트워크 차단을 준비하고, 사람이 주 1회 남긴 자동 실행 허용(permit.json)이 유효할 때만 외부 단계를 만든다.
만든 원고는 앱 작업 파일(data/)로도 저장해, 앱을 켜면 1단계 맨 위 '이어서 하기'로 바로 열린다(work_file).
Blogger 업로드는 여기서 하지 않는다. 사람이 앱에서 검수한 뒤 기존 버튼으로 비공개 초안을 만든다.

지키는 규칙
- 한국 날짜로 하루 1편. 그날 이미 실행 기록이 있으면(실패 포함) 다시 하지 않는다. 밀린 날은 몰아서 만들지 않는다.
- 한 번 실행의 호출 예산을 미리 정한다(BUDGET). 넘으면 그 자리에서 멈춘다. 자동 재시도·다른 AI로 전환 없음.
- 잠금 파일이 남아 있거나 이전 실행이 '실행 중'으로 남아 있으면(비정상 종료) 외부 호출 0건으로 멈추고 알린다.
- 자동 점검(gate)을 모두 통과해도 '사람 최종 검수'를 대신하지 않는다. 결과는 비공개 초안 후보일 뿐이고
  공개 게시는 사람이 한다.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import uuid
from zoneinfo import ZoneInfo

from case_evidence import MARKER, auto_link
from evidence_candidates import CURRENT_METHOD, build_candidates
from review_scope import can_confirm_commentary, classify
from manual_sources import revision as manual_revision
import site_notice
from storage import atomic_write
import tavily_free

SEOUL = ZoneInfo('Asia/Seoul')
STORE_FOLDER = 'auto-daily-v1'
# 한 번 실행(글 1편)에서 쓸 수 있는 최대 호출 수. Claude 대조는 무인 실행에 없다(사람이 버튼으로).
# 검색은 실제로 1회만 쓰지만(produce), 상한은 2로 둔다(독립 검토 지적: 과잉 설계. 판단만 기록, 이번에 바꾸지 않음).
BUDGET = dict(search=2, generate=1)
MAX_COLLECT_URLS = 8
MIN_SOURCES = 2
# 시작 전 남은 양이 이번 예산의 몇 배 이상이어야 하는지(사람이 쓸 몫을 남김).
RESERVE_FACTOR = 2
DUPLICATE_OVERLAP = 0.6
# 사람이 주 1회 남기는 자동 실행 허용(Gemini 무료 등급·결제 미연결, Tavily 무료 요금제 확인 포함). 실행 파일이 쓴다.
PERMIT_FILE = 'permit.json'
PERMIT_DAYS = 7
STUCK_HOURS = 2
BLOCKED_WORDS_FILE = 'blocked-words.txt'
SUMMARY_FILE = '오늘의-자동-초안.txt'

WORK_SUFFIX = '_자동초안.json'  # 앱 작업 파일 이름의 끝. 1단계 '이어서 하기'가 자동 초안임을 표시할 때 본다.
AI_REVIEW_NOTE = '앱 4단계 간편 검수에서 "동의하고 AI에 검수 맡기기" 버튼으로 사람이 실행(무인 실행에서는 하지 않음)'

STATUS_TEXT = {
    'passed': '자동 점검 통과 · 앱에서 검수할 차례',
    'needs_review': '자동 점검 불통과 · 앱에서 사람이 검토 필요',
    'failed': '중간에 실패 · 그날은 다시 시도하지 않음',
    'no_topic': '대기열에 쓸 주제가 없음',
    'already_done': '오늘은 이미 실행함',
    'blocked': '이전 실행 기록을 확인해야 해서 시작하지 않음',
    'quota_low': '남은 사용량이 부족해 시작하지 않음',
    'not_permitted': '주 1회 자동 실행 허용이 없거나 만료돼 시작하지 않음',
    'interrupted': '중단된 실행(사람이 정리함) · 그날은 다시 시도하지 않음',
}


class AutoDailyError(Exception):
    """정해진 문구만 담는다(키·원문을 담지 않음)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def today(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(SEOUL).date().isoformat()


def default_folder():
    base = os.environ.get('LOCALAPPDATA')
    if os.name != 'nt' or not base:
        raise AutoDailyError('NO_FOLDER', '저장 위치(%LOCALAPPDATA%)를 확인할 수 없습니다. --dir로 폴더를 지정하세요.')
    return Path(base) / 'AIBlogAutomation' / STORE_FOLDER


# ---------------------------------------------------------------- 기록(대기열·실행 이력·잠금)

class Store:
    """폴더 하나에 queue.json(주제 대기열), history.json(실행 이력), run.lock(실행 중 잠금), results/를 둔다."""

    def __init__(self, folder):
        self.folder = Path(folder)

    def _path(self, name):
        return self.folder / name

    def _read(self, name, key):
        path = self._path(name)
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise AutoDailyError('STORE', f'{name} 파일을 읽지 못했습니다. 파일을 확인하세요(자동으로 고치지 않음).') from None
        if type(data) is not dict or data.get('version') != 1 or type(data.get(key)) is not list:
            raise AutoDailyError('STORE', f'{name} 파일 형식이 올바르지 않습니다(자동으로 고치지 않음).')
        return data[key]

    def _write(self, name, key, values):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self._path(name)
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(json.dumps({'version': 1, key: values}, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(temp, path)

    def queue(self):
        topics = self._read('queue.json', 'topics')
        if any(type(t) is not str for t in topics):
            raise AutoDailyError('STORE', 'queue.json의 주제는 글자여야 합니다.')
        return topics

    def stuck(self, now=None):
        """끝나지 않은 채 멈춘 실행이 있는지. 잠금은 예약의 최대 실행 시간(30분)을 넉넉히 넘긴 것만 멈춘 것으로 본다."""
        try:
            locked = datetime.fromtimestamp(self._path('run.lock').stat().st_mtime, timezone.utc)
        except FileNotFoundError:
            return any(run.get('status') == 'running' for run in self.history())
        return (now or datetime.now(timezone.utc)) - locked > timedelta(hours=STUCK_HOURS)

    def replace_queue(self, topics, expected):
        """앱 화면에서 사람이 고친 목록으로 바꾼다. 실행 중이거나 화면에 보이던 목록(expected)이 아니면 바꾸지 않는다."""
        if not self.acquire():
            raise AutoDailyError('LOCKED', '자동 초안이 실행 중이라 저장하지 않았습니다. 잠시 뒤 다시 누르세요.')
        try:
            if self.queue() != expected:
                raise AutoDailyError('CHANGED', '그 사이 주제 목록이 바뀌었습니다. 새 목록을 보고 다시 고쳐 주세요.')
            self.set_queue(' '.join(topic.split()) for topic in topics if topic.strip())
        finally:
            self.release()

    def last_summary(self):
        try:
            return self._path(SUMMARY_FILE).read_text(encoding='utf-8')
        except (OSError, ValueError):
            return ''

    def set_queue(self, topics):
        self._write('queue.json', 'topics', list(topics))

    def add_topic(self, topic):
        topic = ' '.join(str(topic).split())
        if not topic:
            raise AutoDailyError('TOPIC', '빈 주제는 넣을 수 없습니다.')
        self.set_queue(self.queue() + [topic])

    def history(self):
        return self._read('history.json', 'runs')

    def set_history(self, runs):
        self._write('history.json', 'runs', runs)

    def acquire(self):
        """잠금 파일을 새로 만들 때만 True. 남아 있으면 지우지 않고 False(사람이 확인 후 --unlock)."""
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            with open(self._path('run.lock'), 'x', encoding='utf-8') as lock:
                lock.write(datetime.now(timezone.utc).isoformat(timespec='seconds'))
        except FileExistsError:
            return False
        return True

    def release(self):
        try:
            self._path('run.lock').unlink()
        except FileNotFoundError:
            pass

    def blocked_words(self):
        """자동 금지 단어(한 줄에 하나, # 줄은 설명). 근무지 관련 단어는 저장소가 아니라 이 PC 파일에만 둔다."""
        path = self._path(BLOCKED_WORDS_FILE)
        if not path.exists():
            return ()
        try:
            lines = path.read_text(encoding='utf-8-sig').splitlines()
        except (OSError, ValueError):
            raise AutoDailyError('STORE', f'{BLOCKED_WORDS_FILE}을 읽지 못했습니다.') from None
        return tuple(line.strip() for line in lines if line.strip() and not line.strip().startswith('#'))

    def save_result(self, record, draft=''):
        folder = self.folder / 'results'
        folder.mkdir(parents=True, exist_ok=True)
        stem = record['date'] + '-' + record['id'][:8]
        (folder / (stem + '.json')).write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
        if draft:
            (folder / (stem + '-원고.txt')).write_text(draft, encoding='utf-8')
        (self.folder / SUMMARY_FILE).write_text(summary_text(record), encoding='utf-8')
        return folder / (stem + '.json')


# ---------------------------------------------------------------- 주 1회 자동 실행 허용

def permit_problem(folder, environ, now=None):
    """자동 실행 허용이 유효하지 않은 이유(유효하면 ''). 외부 호출 없음.

    permit.json = {"version": 1, "confirmed_at": 시각(시간대 포함), "days": 7,
                   "gemini_key_sha256": …, "tavily_key_sha256": …}. 사람이 확인한 지 7일 안이고,
    지금 실행 파일이 넣은 키가 그때 확인한 키와 같아야 한다(키를 바꾸면 다시 확인)."""
    now = now or datetime.now(timezone.utc)
    path = Path(folder) / PERMIT_FILE
    if not path.is_file():
        return '자동 실행 허용 기록이 없습니다. 자동 초안 허용 실행 파일로 주 1회 확인하세요.'
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        stamp = datetime.fromisoformat(data['confirmed_at'])
        if (type(data) is not dict or data.get('version') != 1 or data.get('days') != PERMIT_DAYS
                or stamp.utcoffset() is None):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return '자동 실행 허용 기록의 형식이 올바르지 않습니다. 다시 확인하세요.'
    if not stamp <= now < stamp + timedelta(days=PERMIT_DAYS):
        return f'자동 실행 허용이 만료됐습니다({PERMIT_DAYS}일). 자동 초안 허용 실행 파일로 다시 확인하세요.'
    for field, variable in (('gemini_key_sha256', 'GEMINI_FREE_KEY_SHA256'),
                            ('tavily_key_sha256', 'TAVILY_FREE_KEY_SHA256')):
        value = data.get(field)
        if type(value) is not str or not re.fullmatch('[0-9a-f]{64}', value) or environ.get(variable) != value:
            return '허용할 때 확인한 키와 지금 키가 다릅니다. 다시 확인하세요.'
    return ''


# ---------------------------------------------------------------- 주제 고르기(로컬만)

def _words(text):
    return {w for w in re.findall(r'[0-9A-Za-z가-힣]+', text.casefold()) if len(w) >= 2 and not w.isdigit()}


def duplicate_of(topic, used):
    """이미 쓴 주제 중 단어가 많이 겹치는 것(겹침 비율 0.6 이상) 또는 같은 글자."""
    words = _words(topic)
    for old in used:
        other = _words(old)
        if ' '.join(topic.split()) == ' '.join(old.split()):
            return old
        if words and other and len(words & other) / len(words | other) >= DUPLICATE_OVERLAP:
            return old
    return None


def topic_problem(topic, used, blocked_words):
    """주제를 쓸 수 없는 이유(없으면 '')."""
    import gemini_operating
    try:
        if len(topic) > gemini_operating.MAX_TOPIC_CHARS:
            return '주제가 100자를 넘습니다.'
        gemini_operating.check_topic(topic)
    except Exception:
        return '연락처·주민번호 형식·키·경로가 섞인 주제는 보내지 않습니다.'
    if any(word and word in topic for word in blocked_words):
        return '자동 금지 단어가 들어 있습니다.'
    old = duplicate_of(topic, used)
    if old:
        return f'이미 다룬 주제와 겹칩니다: {old}'
    return ''


def pick_topic(queue, used, blocked_words):
    """(고른 주제 또는 None, 건너뛴 주제 [(주제, 이유)], 남은 대기열)."""
    skipped = []
    for index, topic in enumerate(queue):
        problem = topic_problem(topic, used, blocked_words)
        if problem:
            skipped.append((topic, problem))
            continue
        return topic, skipped, queue[index + 1:]
    return None, skipped, []


# ---------------------------------------------------------------- 예산

class Budget:
    def __init__(self, limits=None):
        self.limits = dict(BUDGET if limits is None else limits)
        self.used = dict.fromkeys(self.limits, 0)

    def spend(self, kind):
        if self.used[kind] >= self.limits[kind]:
            raise AutoDailyError('BUDGET', f'이번 실행의 {kind} 예산({self.limits[kind]}회)을 다 써서 멈췄습니다.')
        self.used[kind] += 1


def quota_problem(steps):
    """steps.remaining()이 있으면 남은 양이 예산의 RESERVE_FACTOR배 이상인지 본다(외부 호출 없이 원장만)."""
    remaining = getattr(steps, 'remaining', None)
    if remaining is None:
        return ''
    left = remaining()
    for kind, need in BUDGET.items():
        if type(left.get(kind)) is not int or left[kind] < need * RESERVE_FACTOR:
            return f'{kind} 남은 양이 {need * RESERVE_FACTOR}회 미만입니다.'
    return ''


# ---------------------------------------------------------------- 자동 점검(비공개 초안 후보 기준)

def fact_sentences(book):
    """대조 대상 사실 문장: 소제목·전환·해설(숫자·인용·사실 주제 없는 문장)을 뺀 나머지."""
    rows = []
    for sentence in book['sentences']:
        kind, _ = classify(sentence['text'])
        if kind in ('transition', 'commentary') or can_confirm_commentary(sentence['text']):
            continue
        rows.append(sentence)
    return rows


def commentary_count(book):
    return len(book['sentences']) - len(fact_sentences(book))


def gate(draft, title, sources, book, blocked_words=()):
    """로컬 자동 점검. 통과 못 한 이유 목록(빈 목록 = 통과). AI 대조(사람이 버튼으로)와 사람 최종 검수를 대신하지 않는다."""
    import gemini_operating
    reasons = []
    usable = [row for row in sources if not site_notice.row_body_short(row)]
    if len(usable) < MIN_SOURCES:
        reasons.append(f'본문이 충분한 등록 원문이 {MIN_SOURCES}건 미만입니다({len(usable)}건).')
    if not any(tavily_free.is_official(row.get('url', '')) for row in usable):
        reasons.append('[공식] 출처가 하나도 없습니다.')
    if not draft.strip():
        reasons.append('원고가 비어 있습니다.')
    ids = {row['source_id'] for row in sources}
    cited = {part.strip() for found in MARKER.findall(draft) for part in re.split(r'[,;]', found)}
    if not cited:
        reasons.append('원고에 [자료 ID] 인용이 없습니다.')
    elif cited - ids:
        reasons.append('원고가 등록되지 않은 자료 ID를 인용합니다.')
    facts = fact_sentences(book)
    candidates = {c['candidate_id']: c for s in book['sentences'] for c in s['candidates']}
    unlinked = [s for s in facts if s['sentence_id'] not in book['selections']]
    if unlinked:
        reasons.append(f'근거가 자동 연결되지 않은 사실 문장이 {len(unlinked)}개 있습니다.')
    mismatched = [s for s in facts if candidates.get(book['selections'].get(s['sentence_id']), {})
                  .get('numeric_review', {}).get('status') == 'suspected_mismatch']
    if mismatched:
        reasons.append(f'수치가 원문과 다를 수 있는 문장이 {len(mismatched)}개 있습니다.')
    try:
        gemini_operating._sensitive(title + '\n' + draft, public=True, contacts=True)
    except Exception:
        reasons.append('원고에 연락처·주민번호 형식·키 같은 내용이 있습니다.')
    if any(site_notice.is_site_notice(p) for p in re.split(r'\n\s*\n', draft) if p.strip()):
        reasons.append('사이트 안내 문구가 원고에 들어 있습니다.')
    if any(word and (word in draft or word in title) for word in blocked_words):
        reasons.append('자동 금지 단어가 원고에 들어 있습니다.')
    return reasons


# ---------------------------------------------------------------- 실행

def produce(topic, steps, budget, made):
    """주제 1개로 원고와 점검 재료를 만든다. 외부 일은 steps(검색·수집·원고)만, 각 호출은 예산을 먼저 쓴다.

    결과는 넘겨받은 made에 채운다. 원고를 받자마자 made['draft']에 넣으므로, 그 뒤 어떤 오류가 나도
    호출한 쪽(run_once)이 원고를 결과 파일로 남길 수 있다(Gemini 1회를 쓴 결과를 잃지 않게)."""
    budget.spend('search')
    found = list(steps.search(topic))
    urls = [row['url'] for row in found if row.get('official')][:MAX_COLLECT_URLS]
    urls += [row['url'] for row in found if not row.get('official')][:MAX_COLLECT_URLS - len(urls)]
    if not urls:
        raise AutoDailyError('NO_RESULTS', '검색 결과에 수집할 HTTPS 자료가 없습니다.')
    sources = list(steps.collect(urls))
    usable = [row for row in sources if not site_notice.row_body_short(row)]
    if len(usable) < MIN_SOURCES or not any(tavily_free.is_official(row.get('url', '')) for row in usable):
        # 돈이 드는 원고 생성 전에 멈춘다.
        raise AutoDailyError('FEW_SOURCES', '본문이 충분한 공식 자료를 모으지 못해 원고를 만들지 않았습니다.')
    made['sources'] = usable
    budget.spend('generate')
    draft = steps.generate(topic, usable)
    if type(draft) is not str or not draft.strip():
        raise AutoDailyError('EMPTY_DRAFT', '원고가 비어 있습니다.')
    made['draft'] = draft
    book = auto_link(build_candidates(draft, usable, topic, method=CURRENT_METHOD))
    made.update(book=book, facts=len(fact_sentences(book)))
    return made


def save_work(work_dir, topic, made, now=None):
    """만든 원고를 앱이 그대로 여는 새 작업 파일로 저장하고 파일 이름을 돌려준다. 기존 파일은 덮어쓰지 않는다.

    검수·승인 기록은 넣지 않는다. 앱에서 열면 처음부터 사람이 검수한다."""
    stamp = (now or datetime.now(timezone.utc)).astimezone(SEOUL)
    sources = made.get('sources', [])
    data = {'블로그 주제': topic, '참고자료': '', '저장한 날짜와 시간': stamp.isoformat(timespec='microseconds'),
            'work_id': str(uuid.uuid4()), '원고': made['draft'],
            'v0.2': dict(schema_version='0.2.2', mock=False, manual_sources=sources,
                         manual_sources_revision=manual_revision(sources), evidence_candidates=made.get('book'),
                         draft_title=topic, draft_body=made['draft'], publication_ready=False)}
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    path = work_dir / (stamp.strftime('blog_%Y%m%d_%H%M%S_%f') + WORK_SUFFIX)
    atomic_write(path, data, new=True)
    return path.name


def run_once(store, steps, *, now=None, blocked_words=(), work_dir=None):
    """하루 1회 실행. 결과 기록(dict)을 돌려주고 결과 파일을 남긴다. work_dir을 주면 앱 작업 파일도 만든다."""
    date = today(now)
    record = dict(id=str(uuid.uuid4()), date=date, topic='', status='', reasons=[], skipped=[],
                  used={}, started=(now or datetime.now(timezone.utc)).isoformat(timespec='seconds'))
    if not store.acquire():
        record.update(status='blocked', reasons=['잠금 파일(run.lock)이 남아 있습니다. 다른 실행이 진행 중이거나 비정상 '
                                                 '종료됐습니다. 2시간이 지나도 그대로면 앱 1단계 "하루 1편 자동 초안"에서 '
                                                 '"멈춘 실행 정리"를 누르세요.'])
        store.save_result(record)
        return record
    try:
        runs = store.history()
        if any(run.get('date') == date for run in runs):
            record.update(status='already_done', reasons=['오늘(한국 날짜) 실행 기록이 이미 있습니다.'])
            return record
        if any(run.get('status') == 'running' for run in runs):
            record.update(status='blocked', reasons=['이전 실행이 끝나지 않은 채 남아 있습니다. 앱 1단계 '
                                                     '"하루 1편 자동 초안"에서 "멈춘 실행 정리"를 누르세요.'])
            store.save_result(record)
            return record
        problem = quota_problem(steps)
        if problem:
            record.update(status='quota_low', reasons=[problem])
            store.save_result(record)
            return record
        # 원고가 나온 주제만 '이미 다룬 주제'다. 검색 실패 등으로 원고가 없던 주제는 사람이 다시 넣을 수 있다.
        used = [run['topic'] for run in runs if run.get('drafted')]
        topic, skipped, rest = pick_topic(store.queue(), used, blocked_words)
        record['skipped'] = [dict(topic=t, reason=r) for t, r in skipped]
        if topic is None:
            store.set_queue([])
            # 외부 호출이 없었으므로 오늘 실행으로 치지 않는다(주제를 넣고 다시 실행 가능).
            record.update(status='no_topic', reasons=['대기열에 쓸 수 있는 주제가 없습니다. 주제를 추가해 주세요.'])
            store.save_result(record)
            return record
        # 외부 호출 전에 '실행 중'을 먼저 남긴다. 도중에 프로그램이 죽으면 다음 실행이 멈추고 알린다.
        record.update(topic=topic, status='running')
        store.set_queue(rest)
        store.set_history(runs + [dict(record)])
        budget = Budget()
        made = {}
        try:
            produce(topic, steps, budget, made)
            reasons = gate(made['draft'], topic, made['sources'], made['book'], blocked_words)
            record.update(status='needs_review' if reasons else 'passed', reasons=reasons,
                          facts=made['facts'], commentary=commentary_count(made['book']),
                          sources=len(made['sources']))
        except AutoDailyError as error:
            record.update(status='failed', reasons=[str(error)], code=error.code)
        except Exception:
            record.update(status='failed', reasons=['처리 중 예상하지 못한 오류가 났습니다. 다시 시도하지 않습니다.'],
                          code='UNKNOWN')
        if record['status'] == 'failed' and made.get('draft'):
            record['reasons'].append('원고는 만들어져 결과 폴더에 남겼습니다(앱에서 사람이 검토).')
        record['drafted'] = bool(made.get('draft'))
        if made.get('draft') and work_dir is not None:
            try:
                record['work_file'] = save_work(work_dir, topic, made, now)
            except Exception:  # 어떤 오류든 이미 받은 원고는 아래 결과 폴더에 남긴다
                record['reasons'].append('앱 작업 파일을 만들지 못했습니다. 원고는 결과 폴더에 있습니다.')
        record['ai_review'] = AI_REVIEW_NOTE
        record['used'] = dict(budget.used)
        record['finished'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
        store.set_history(runs + [dict(record)])
        store.save_result(record, made.get('draft', ''))
        return record
    finally:
        store.release()


def resolve_running(store, now=None):
    """'실행 중'으로 남은 기록(비정상 종료)을 '중단됨'으로 바꾼다. 바꾼 건수를 돌려준다. 외부 호출 없음.

    잠금 파일이 있으면 실제로 실행 중일 수 있으므로 손대지 않는다(먼저 확인 후 --unlock). 기록의 날짜는 그대로라
    그날은 다시 실행하지 않는다(하루 1회 규칙 유지). history.json을 사람이 직접 고칠 필요가 없게 하는 명령이다."""
    if store._path('run.lock').exists():
        raise AutoDailyError('LOCKED', '잠금 파일(run.lock)이 있어 정리하지 않았습니다. 실행 중인 것이 없는지 확인한 뒤 '
                                       '--unlock을 먼저 하세요.')
    runs = store.history()
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec='seconds')
    changed = 0
    for run in runs:
        if type(run) is dict and run.get('status') == 'running':
            run.update(status='interrupted', resolved=stamp,
                       reasons=list(run.get('reasons') or []) + ['비정상 종료로 남은 기록을 사람이 정리함.'])
            changed += 1
    if changed:
        store.set_history(runs)
    return changed


def summary_text(record):
    lines = [f"[{record['date']}] {STATUS_TEXT.get(record['status'], record['status'])}"]
    if record.get('topic'):
        lines.append('주제: ' + record['topic'])
    if 'facts' in record:
        lines.append(f"사실 문장 {record['facts']}개(AI 대조 대상) · 해설·소제목 {record['commentary']}개(대조 안 함) · "
                     f"자료 {record['sources']}건")
    if record.get('used'):
        lines.append('사용: ' + ', '.join(f'{k} {v}회' for k, v in record['used'].items()))
    if record.get('work_file'):
        lines.append('앱에서 열기: 1단계 맨 위 "이어서 하기" 또는 작업 목록의 ' + record['work_file'])
    if record.get('ai_review'):
        lines.append('AI 대조: ' + record['ai_review'])
    lines += ['- ' + reason for reason in record.get('reasons', [])]
    lines += [f"- 건너뛴 주제: {row['topic']} ({row['reason']})" for row in record.get('skipped', [])]
    lines.append('공개 게시는 사람이 합니다. 자동 점검 통과는 사람 최종 검수를 대신하지 않습니다.')
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------- 명령줄(가상 자료만)

class DemoSteps:
    """외부 연결 없이 흐름을 보여 주는 가상 단계. 실제 Tavily·Gemini·Claude를 부르지 않는다."""

    def __init__(self):
        from manual_sources import make_source
        self._make = make_source

    def search(self, topic):
        return [dict(url='https://www.example.go.kr/demo/1', official=True),
                dict(url='https://www.example.go.kr/demo/2', official=True)]

    def collect(self, urls):
        main = ('「가상청년수당」은 만 19세부터 34세까지의 청년을 대상으로 합니다. 「가상청년수당」 지원 금액은 월 10만 원이며 '
                '최대 12개월 동안 지급합니다. 「가상청년수당」 신청은 2027년 1월 2일부터 1월 31일까지 온라인으로 받습니다. ') * 3
        desk = '가상 기관은 정책 안내 상담 창구를 운영합니다. 상담은 평일 오전 9시부터 오후 6시까지 받습니다. ' * 8
        return [self._make('「가상청년수당」 안내', '가상 기관', url=urls[0], published_at='2026-12-01', text=main),
                self._make('가상 기관 상담 창구', '가상 기관', url=urls[1], published_at='2026-12-01', text=desk)]

    def generate(self, topic, sources):
        sid = sources[0]['source_id']
        return (f'「가상청년수당」은 만 19세부터 34세까지의 청년을 대상으로 합니다 [자료 ID: {sid}].\n\n'
                f'「가상청년수당」 지원 금액은 월 10만 원이며 최대 12개월 동안 지급합니다 [자료 ID: {sid}].')


def run_from_environment(store, *, environ=None, now=None, build=None, root=None):
    """실제 1회 실행. 자동 초안 실행 파일(AIBLOG_AUTO_DAILY=1)에서만, 주 1회 허용이 유효할 때만 외부 단계를 만든다."""
    environ = os.environ if environ is None else environ
    if environ.get('AIBLOG_AUTO_DAILY') != '1':
        print('실제 실행은 자동 초안 실행 파일로만 합니다(키·네트워크 차단을 실행 파일이 준비).')
        return 2
    problem = permit_problem(store.folder, environ, now)
    if problem:
        record = dict(id=str(uuid.uuid4()), date=today(now), topic='', status='not_permitted', reasons=[problem],
                      skipped=[], used={})
        store.save_result(record)
        print(summary_text(record), end='')
        return 0
    if build is None:
        import auto_steps
        build = auto_steps.build
    root = Path(__file__).resolve().parent if root is None else Path(root)
    record = run_once(store, build(root, environ=environ), now=now, blocked_words=store.blocked_words(),
                      work_dir=root / 'data')
    print(summary_text(record), end='')
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description='하루 1편 자동 초안 (--demo: 가상 실행, --run: 자동 초안 실행 파일 전용)')
    parser.add_argument('--dir', help='대기열·이력·결과를 둘 폴더(생략하면 %%LOCALAPPDATA%%\\AIBlogAutomation\\auto-daily-v1)')
    parser.add_argument('--add-topic', action='append', default=[], help='주제를 대기열 끝에 추가')
    parser.add_argument('--show', action='store_true', help='대기열과 최근 실행 5건 보기')
    parser.add_argument('--demo', action='store_true', help='가상 자료로 흐름 1회 실행(외부 호출 없음)')
    parser.add_argument('--unlock', action='store_true', help='남은 잠금 파일 제거(실행 중인 것이 없는지 확인한 뒤)')
    parser.add_argument('--resolve-running', action='store_true',
                        help="비정상 종료로 '실행 중'에 남은 기록을 '중단됨'으로 정리(사용량 원장을 확인한 뒤)")
    parser.add_argument('--run', action='store_true',
                        help='실제 1회 실행(자동 초안 실행 파일 전용: 키·허용 확인·네트워크 차단을 실행 파일이 준비)')
    args = parser.parse_args(argv)
    try:
        store = Store(args.dir or default_folder())
        for topic in args.add_topic:
            store.add_topic(topic)
        if args.unlock:
            store.release()
            print('잠금 파일을 지웠습니다.')
        if args.resolve_running:
            print(f"'실행 중'으로 남은 기록 {resolve_running(store)}건을 '중단됨'으로 정리했습니다.")
        if args.show:
            print('대기열:', *(f'  {i}. {t}' for i, t in enumerate(store.queue(), 1)), sep='\n')
            for run in store.history()[-5:]:
                print(f"{run['date']} {run.get('topic', '')} → {STATUS_TEXT.get(run['status'], run['status'])}")
        if args.run:
            return run_from_environment(store)
        if args.demo:
            record = run_once(store, DemoSteps())
            print(summary_text(record), end='')
        elif not (args.add_topic or args.show or args.unlock or args.resolve_running):
            parser.print_help()
            return 2
    except AutoDailyError as error:
        print(error)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
