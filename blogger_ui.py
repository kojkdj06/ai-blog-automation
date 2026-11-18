"""Session-only Blogger UI. All network calls are explicit guarded callbacks."""
import hashlib
import json
import os
from pathlib import Path
import stat
import uuid

from blogger_blogs import BloggerBlogsError
from blogger_draft import (BloggerDraftClient, prepare_draft, approve_draft,
                           BloggerDraftError, BloggerApprovalError, BloggerUncertainError)
from blogger_oauth import BloggerConnection, BloggerOAuthError, prepare_client_config
from manual_sources import revision as sources_revision
from evidence_candidates import context_revision
from recovery_restore import restore_incomplete

MAX_CONFIG_BYTES = 64 * 1024
CONTENT_CHANGED = '전송 내용이 변경되었습니다. 내용을 다시 확인하고 승인해 주세요.'


class BloggerRuntime:
    """Never journal/serialize this handle; retain the client across work changes."""
    def __init__(self):
        self.connection = BloggerConnection()
        self.client = BloggerDraftClient()
        self.config = None
        self.blogs = ()
        self.selection = None
        self.attempts = {}
        self.last_attempt = None
        self.uncertain = False

    def __getstate__(self):
        raise TypeError('Blogger 연결과 전송 상태를 저장할 수 없습니다.')


def _runtime(state):
    if 'blogger_runtime' not in state:
        state['blogger_runtime'] = BloggerRuntime()
    return state['blogger_runtime']


def _clear_grants(state):
    state.pop('blogger_reviewed', None)
    state.pop('blogger_approved', None)
    state['blogger_grant_epoch'] = str(uuid.uuid4())


def reset_work(state):
    """Load/restore invalidates permissions even for identical work/bytes.

    Run before editor widgets and outside the restore journal: rollback must not
    revive a consumed consent. No editor values, credentials or client guards change.
    """
    _clear_grants(state)  # Revoke first, before any fallible/incomplete transition.
    state['blogger_epoch'] = str(uuid.uuid4())
    state.pop('blogger_binding', None)
    state.pop('blogger_preview_sha256', None)
    state.pop('blogger_identity', None)
    state.pop('blogger_work_id', None)
    state.pop('blogger_error', None)
    runtime = state.get('blogger_runtime')
    if runtime is not None:
        runtime.selection = None


def _identity(state):
    values = [state.get(k, '') for k in ('active_work_id','topic','references','draft_title','draft')]
    values += [sources_revision(state.get('manual_sources', [])),
               state.get('evidence_candidates', {}).get('selections', {})
               if state.get('evidence_candidates') else {}]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def synchronize(state):
    if restore_incomplete(state):
        return False
    current = _identity(state)
    if 'blogger_epoch' not in state or state.get('blogger_work_id') != state.get('active_work_id'):
        reset_work(state)
    same = state.get('blogger_identity') == current
    if not same:
        _clear_grants(state)
        state.pop('blogger_binding', None)
    state['blogger_identity'] = current
    state['blogger_work_id'] = state.get('active_work_id')
    return same


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError()
        value[key] = item
    return value


def load_config(path, root):
    """Explicit bounded read of one user-chosen regular file outside the project."""
    try:
        if type(path) is not str or not path.strip():
            raise ValueError()
        supplied = Path(path).expanduser()
        info = supplied.lstat()
        resolved, project = supplied.resolve(), Path(root).resolve()
        if (not supplied.is_absolute() or supplied.is_symlink()
                or getattr(info, 'st_file_attributes', 0) & 0x400
                or not stat.S_ISREG(info.st_mode)
                or resolved == project or project in resolved.parents):
            raise ValueError()
        with supplied.open('rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_CONFIG_BYTES:
                raise ValueError()
            raw = stream.read(MAX_CONFIG_BYTES + 1)
            after = os.fstat(stream.fileno())
        if (len(raw) > MAX_CONFIG_BYTES or
                (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) !=
                (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)):
            raise ValueError()
        value = json.loads(raw, object_pairs_hook=_unique,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        return prepare_client_config(value)
    except (OSError, ValueError, TypeError, RecursionError):
        raise BloggerOAuthError('OAuth 설정을 읽지 못했습니다. 저장소 밖의 정상적인 Desktop JSON 파일과 크기·권한을 확인하세요.') from None


def _seed_sources(state):
    book = state.get('evidence_candidates')
    if (not book or book.get('context_revision') != context_revision(
            state.get('draft',''), state.get('manual_sources',[]), state.get('draft_title',''))):
        return []
    selected = set(book.get('selections', {}).values())
    return list(dict.fromkeys(c['source_id'] for s in book['sentences'] for c in s['candidates']
                             if c['candidate_id'] in selected))


def current_request(state):
    runtime = _runtime(state)
    blog = runtime.connection.selected_blog(runtime.selection)
    rows = {r['source_id']: r for r in state.get('manual_sources', []) if r.get('url')}
    ids = state.get('blogger_sources_' + state['blogger_epoch'], [])
    if type(ids) is not list or len(ids) != len(set(ids)) or any(i not in rows for i in ids):
        raise BloggerDraftError('선택 출처가 변경되었습니다. 현재 자료를 다시 선택하세요.')
    draft = prepare_draft(blog.blog_id, state.get('draft_title',''), state.get('draft',''),
                          [dict(title=rows[i]['title'], url=rows[i]['url']) for i in ids])
    binding = hashlib.sha256(json.dumps([_identity(state), runtime.selection.catalog_id,
        draft.revision, draft.request_sha256, ids], ensure_ascii=False).encode()).hexdigest()
    return draft, binding


def _preview_content_changed(token, previous_binding, previous_sha256, draft):
    # A stale callback alone is not proof of changed content. Require a known
    # preview token and a valid recorded request hash, then compare actual bytes.
    return (type(token) is str and token == previous_binding
            and len(token) == 64 and all(c in '0123456789abcdef' for c in token)
            and type(previous_sha256) is str and len(previous_sha256) == 64
            and all(c in '0123456789abcdef' for c in previous_sha256)
            and previous_sha256 != draft.request_sha256)


def action(state, root, name, token=None):
    import streamlit as st
    if restore_incomplete(state):
        st.stop()
        return
    try:
        previous_binding = state.get('blogger_binding')
        previous_sha256 = state.get('blogger_preview_sha256')
        same = synchronize(state)
        runtime = _runtime(state)
        if runtime.last_attempt and runtime.last_attempt['phase'] == 'in_flight':
            runtime.last_attempt['phase'], runtime.uncertain = 'uncertain', True
        if name in ('review','approve','send') and not same:
            if name in ('review','approve'):
                draft, _ = current_request(state)
                if _preview_content_changed(token, previous_binding, previous_sha256, draft):
                    state['blogger_error'] = CONTENT_CHANGED
            return
        state.pop('blogger_error', None)
        if name == 'path':
            runtime.connection.disconnect()
            runtime.config, runtime.blogs = None, ()
            reset_work(state)
            return
        if name in ('load','disconnect'):
            config = load_config(state.get('blogger_config_path',''), root) if name == 'load' else runtime.config
            runtime.connection.disconnect()
            runtime.config, runtime.blogs = config, ()
            reset_work(state)
            state['blogger_auth_epoch'], state['blogger_list_epoch'] = str(uuid.uuid4()), str(uuid.uuid4())
            return
        if name == 'connect':
            key = 'blogger_connect_allow_' + state['blogger_auth_epoch']
            if not state.get(key, False) or runtime.config is None:
                raise BloggerOAuthError()
            state['blogger_auth_epoch'] = str(uuid.uuid4())  # Consume before browser/network.
            reset_work(state)
            runtime.connection.connect(runtime.config, allow_network=True)
            return
        if name == 'list':
            key = 'blogger_list_allow_' + state['blogger_list_epoch']
            if not state.get(key, False):
                raise BloggerOAuthError()
            state['blogger_list_epoch'] = str(uuid.uuid4())
            runtime.blogs = ()
            reset_work(state)
            runtime.blogs = runtime.connection.list_blogs(allow_network=True)
            return
        if name == 'select':
            runtime.selection = None
            _clear_grants(state)
            value = state.get('blogger_target_' + state['blogger_epoch'])
            runtime.selection = runtime.connection.select_blog(value, user_selected=True)
            return
        if name == 'sources':
            _clear_grants(state)
            return
        draft, binding = current_request(state)
        if token != binding or state.get('blogger_binding') != binding:
            _clear_grants(state)
            if (name in ('review','approve') and
                    _preview_content_changed(token, previous_binding, previous_sha256, draft)):
                state['blogger_error'] = CONTENT_CHANGED
                return
            raise BloggerDraftError()
        if name == 'review':
            state['blogger_reviewed'] = binding if state.get('blogger_human_' + state['blogger_grant_epoch']) else None
            state.pop('blogger_approved', None)
            state['blogger_transfer_' + state['blogger_grant_epoch']] = False
        elif name == 'approve':
            state['blogger_approved'] = binding if state.get('blogger_transfer_' + state['blogger_grant_epoch']) else None
        elif name == 'send':
            if (state.get('blogger_reviewed') != binding or state.get('blogger_approved') != binding
                    or runtime.uncertain or draft.request_sha256 in runtime.attempts
                    or runtime.client.attempt_state(draft) != 'not_attempted'):
                raise BloggerApprovalError()
            approval = approve_draft(draft, human_confirmed=True,
                                     reviewed_revision=draft.revision, approve_transfer=True)
            attempt = dict(request_sha256=draft.request_sha256, revision=draft.revision,
                           blog_id=draft.blog_id, phase='in_flight')
            runtime.attempts[draft.request_sha256] = runtime.last_attempt = attempt
            _clear_grants(state)  # An interruption cannot revive the two checks.
            try:
                access_token = runtime.connection.access_token_for(runtime.selection, allow_network=True)
                fresh, fresh_binding = current_request(state)
                if fresh_binding != binding or fresh != draft:
                    raise BloggerDraftError()
                receipt = runtime.client.create_draft(fresh, approval=approval,
                                                       allow_network=True, access_token=access_token)
            except BloggerUncertainError:
                attempt['phase'], runtime.uncertain = 'uncertain', True
            except (BloggerDraftError, BloggerOAuthError):
                attempt['phase'] = 'rejected'
            except Exception:
                attempt['phase'], runtime.uncertain = 'uncertain', True
            else:
                attempt.update(phase='succeeded', post_id=receipt.post_id, status=receipt.status)
            # BaseException deliberately propagates with in_flight preserved.
    except (BloggerDraftError, BloggerOAuthError, BloggerBlogsError):
        state['blogger_error'] = 'Blogger 작업을 실행하지 못했습니다. 현재 연결·권한·선택·승인 또는 로컬 설정을 확인하세요. 자동 재시도하지 않습니다.'
    except Exception:
        state['blogger_error'] = 'Blogger 상태를 확인하지 못했습니다. 자동으로 전송하거나 재시도하지 않습니다.'


def render(state, root):
    import streamlit as st
    if restore_incomplete(state):
        return
    st.header('5. Blogger 비공개 초안 임시저장')
    st.warning('공개 게시 기능이 아닙니다. AI·Mock 검토는 사실 검증 완료가 아니며 핵심 사실·수치·날짜를 직접 확인해야 합니다.')
    st.caption('기존 사용자 승인·게시 가능 상태와 별개의 전송입니다. Blogger 서버로 보내기 전 내용 전체를 확인하세요.')
    st.warning('연결·승인·시도 기록은 이 세션에만 있습니다. 세션 재시작·다중 탭에서는 같은 초안이 중복 생성될 수 있으므로 Blogger에서 먼저 확인하세요.')
    try:
        synchronize(state)
    except Exception:
        _clear_grants(state)
        st.error('Blogger 입력 자료를 확인하지 못했습니다. 자료를 확인하세요.')
        return
    runtime = _runtime(state)
    if runtime.last_attempt and runtime.last_attempt['phase'] == 'in_flight':
        runtime.last_attempt['phase'], runtime.uncertain = 'uncertain', True
    for key in ('blogger_auth_epoch','blogger_list_epoch'):
        if key not in state:
            state[key] = str(uuid.uuid4())
    callback = lambda name, token=None: action(state, root, name, token)
    st.text_input('저장소 밖 Desktop OAuth JSON 파일의 절대 경로', key='blogger_config_path',
                  on_change=callback, args=('path',))
    st.caption('설정은 이 PC의 신뢰 가능한 사용자 전용 폴더에 두세요. 경로 입력만으로 파일을 읽거나 로그인하지 않습니다.')
    st.button('OAuth 설정 불러오기', key='blogger_load', on_click=callback, args=('load',))
    st.caption('OAuth 설정: ' + ('메모리에 준비됨 (내용 비표시)' if runtime.config else '미준비'))
    st.checkbox('Google 계정 연결과 Blogger 권한 요청을 허용합니다. 권한은 초안 전용이 아닙니다.',
                key='blogger_connect_allow_' + state['blogger_auth_epoch'])
    st.button('Google 계정 연결', key='blogger_connect', on_click=callback, args=('connect',),
              disabled=runtime.config is None or runtime.connection.connected)
    st.button('Google 연결 해제', key='blogger_disconnect', on_click=callback, args=('disconnect',),
              disabled=not runtime.connection.connected)
    st.text('Google 연결 상태: ' + ('연결됨' if runtime.connection.connected else '연결되지 않음'))
    st.checkbox('연결한 계정의 Blogger 블로그 목록 조회를 허용합니다.',
                key='blogger_list_allow_' + state['blogger_list_epoch'])
    st.button('Blogger 블로그 목록 조회', key='blogger_list', on_click=callback, args=('list',),
              disabled=not runtime.connection.connected)
    choices = {blog.blog_id:blog for blog in runtime.blogs}
    epoch = state['blogger_epoch']
    st.selectbox('대상 Blogger 블로그 (직접 선택)', list(choices), index=None,
                 format_func=lambda i: choices[i].name + ' · ' + i, key='blogger_target_' + epoch,
                 on_change=callback, args=('select',))
    links = {r['source_id']:r for r in state.get('manual_sources',[]) if r.get('url')}
    source_key = 'blogger_sources_' + epoch
    if source_key not in state:
        state[source_key] = [i for i in _seed_sources(state) if i in links]
    else:
        state[source_key] = [i for i in state[source_key] if i in links]
    st.multiselect('초안에 첨부할 등록 출처 링크', list(links), key=source_key,
                   format_func=lambda i:links[i]['title'], on_change=callback, args=('sources',))
    st.caption('4.의 선택 근거에 해당하는 등록 자료를 초기 선택으로 사용합니다. 이 목록은 기존 근거 선택을 변경하지 않습니다. URL이 없는 자료·Mock 요약은 첨부하지 않습니다.')
    try:
        draft, binding = current_request(state)
    except (BloggerDraftError, BloggerOAuthError):
        draft = None
        state.pop('blogger_binding', None)
        _clear_grants(state)
        st.info('대상 블로그를 선택하고 비어 있지 않은 제목·원고와 첨부 출처를 확인하세요.')
    if draft is not None:
        if state.get('blogger_binding') != binding:
            _clear_grants(state)
            state['blogger_binding'] = binding
        state['blogger_preview_sha256'] = draft.request_sha256
        blog = runtime.connection.selected_blog(runtime.selection)
        st.subheader('최종 전송 미리보기 — 아래 내용만 Blogger로 전송')
        st.text('대상: ' + blog.name + ' / ID: ' + blog.blog_id + ' / URL: ' + blog.url)
        st.text('원고 제목: ' + draft.title)
        st.text(draft.body)
        for link in draft.sources:
            st.text('선택 출처: ' + link.title + ' / ' + link.url)
        st.caption('전송 크기: ' + str(len(draft.request_bytes)) + ' bytes / 요청 SHA-256: ' + draft.request_sha256)
        with st.expander('실제 전송 JSON 전체 (인증 정보 제외)'):
            st.code(draft.request_bytes.decode('utf-8'), language='json')
        st.caption('본문·제목은 일반 텍스트로 escape합니다. HTML·스크립트를 실행하거나 출처를 추가 수집하지 않습니다. 개인정보는 전송 전에 직접 제외하세요.')
        grant = state['blogger_grant_epoch']
        st.checkbox('현재 원고의 핵심 사실·수치·날짜와 선택 출처를 직접 확인했습니다. 사실 검증 완료·공개 게시 승인은 아닙니다.',
                    key='blogger_human_' + grant, on_change=callback, args=('review',binding))
        st.checkbox('미리보기의 내용과 대상 블로그에 비공개 초안 1건을 전송하는 데 별도로 동의합니다.',
                    key='blogger_transfer_' + grant, on_change=callback, args=('approve',binding))
        blocked = (runtime.uncertain or draft.request_sha256 in runtime.attempts
                   or runtime.client.attempt_state(draft) != 'not_attempted')
        st.button('Blogger 비공개 초안 1건 임시저장', key='blogger_send', on_click=callback, args=('send',binding),
                  disabled=blocked or state.get('blogger_reviewed') != binding or state.get('blogger_approved') != binding)
        if blocked:
            st.warning('이 요청은 이미 시도했거나 결과가 불확정입니다. 다시 전송하지 말고 Blogger에서 결과를 확인하세요.')
    attempt = runtime.last_attempt
    if attempt:
        st.caption('마지막 전송 시도 (현재 편집 내용과 다를 수 있음) / 대상 블로그 ID: ' + attempt['blog_id'])
        st.text('전송 당시 요청 SHA-256: ' + attempt['request_sha256'])
        if attempt['phase'] == 'succeeded':
            st.success('비공개 초안 응답 확인 완료 / 초안 ID: ' + attempt['post_id'] + ' / 상태: ' + attempt['status'])
        elif attempt['phase'] == 'rejected':
            st.error('초안 전송이 중단·거부되었습니다. 인증·권한·현재 요청을 확인하세요. 같은 요청을 자동 재전송하지 않습니다.')
        else:
            st.error('초안 생성 결과 불확정 — 생성됐을 수 있습니다. 이 세션의 추가 전송을 차단했습니다. Blogger에서 먼저 확인하세요.')
    if state.get('blogger_error'):
        st.error(state['blogger_error'])
