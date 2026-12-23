"""Blogger UI integration using only temporary work/config files and Fake HTTP."""
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from streamlit.runtime.scriptrunner_utils.exceptions import StopException
from app_test_support import app_source
import blogger_ui as ui
from blogger_oauth import BloggerConnection, BloggerOAuthError
from blogger_attempt_store import AttemptStoreError
from blogger_draft import BloggerDraftClient
from blogger_transport import HTTPResponse
from evidence_candidates import build_candidates
from final_review import ITEMS, STATE, apply_action, synchronize as sync_final
from manual_sources import make_source
import publication
from recovery import RecoveryStore
from recovery_restore import RESTORE_TRANSACTION, RestoreTransaction
from test_blogger_oauth import CONFIG, SECRET, TOKEN, FakeCredentials, FakeFlow, FakeBlogs, catalog
from test_blogger_draft import FakeTransport, install_test_attempt_stores


class BloggerUITests(unittest.TestCase):
    def setUp(self):
        install_test_attempt_stores(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/'project'
        self.root.mkdir()
        self.config_path = Path(self.tmp.name)/'desktop.json'
        self.config_path.write_text(json.dumps(CONFIG), encoding='utf-8')
        self.flow = FakeFlow(FakeCredentials())
        self.factory = unittest.mock.MagicMock(return_value=self.flow)
        self.blogs, self.post = FakeBlogs(), FakeTransport()
        self.connection = BloggerConnection(flow_factory=self.factory, blogs_transport=self.blogs)
        self.client = BloggerDraftClient(self.post)
        for name,value in [('BloggerConnection',self.connection),('BloggerDraftClient',self.client)]:
            p = patch('blogger_ui.'+name,return_value=value)
            p.start()
            self.addCleanup(p.stop)
        self.source = make_source('가상 선택 자료','기관',url='https://example.invalid/source',
                                  text='가상 지원금은 10만원입니다.')
        self.draft = '가상 지원금은 10만원입니다 [자료 ID: ' + self.source['source_id'] + '].'
        self.app = AppTest.from_string(app_source(self.root))
        for key,value in dict(topic='가상 주제',references='가상 참고',draft_title='가상 제목',
                              draft=self.draft,manual_sources=[self.source]).items():
            self.app.session_state[key] = value
        self.app.run()
        self.assertFalse(self.app.exception)

    def click(self,key):
        self.app.button(key=key).click().run()
        self.assertFalse(self.app.exception)

    def item(self,kind,prefix):
        return next(x for x in getattr(self.app,kind) if x.key and x.key.startswith(prefix))

    def connect(self):
        self.app.text_input(key='blogger_config_path').set_value(str(self.config_path)).run()
        self.click('blogger_load')
        self.item('checkbox','blogger_connect_allow_').check().run()
        self.click('blogger_connect')
        self.item('checkbox','blogger_list_allow_').check().run()
        self.click('blogger_list')

    def select(self):
        self.item('selectbox','blogger_target_').select('12345').run()

    def complete_final(self):
        state = dict(self.app.session_state._state.filtered_state)
        review = sync_final(state)
        for item in ITEMS:
            self.assertTrue(apply_action(state, review.epoch, item, 'manual', '가상 등록 원문 직접 대조'))
        self.app.session_state[STATE] = state[STATE]
        self.app.run()

    def approve(self):
        self.complete_final()
        self.item('checkbox','blogger_human_').check().run()
        self.item('checkbox','blogger_transfer_').check().run()
        self.assertFalse(self.app.button(key='blogger_send').disabled)

    def editor(self):
        return {k:deepcopy(self.app.session_state[k]) for k in
                ('draft','draft_title','manual_sources','draft_revision_history','approval','approved_version')
                if k in self.app.session_state}

    def test_final_review_hold_blocks_ui_and_direct_send_before_token_or_reservation(self):
        self.connect()
        self.select()
        state = self.app.session_state
        draft, token = ui.current_request(dict(state._state.filtered_state))
        state['blogger_reviewed'] = state['blogger_approved'] = token
        self.app.run()
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertTrue(any('최종 검수를 완료' in box.value for box in self.app.warning))
        direct_state = dict(state._state.filtered_state)
        direct_state['blogger_reviewed'] = direct_state['blogger_approved'] = token
        with patch.object(self.connection, 'access_token_for', side_effect=AssertionError) as access:
            ui.action(direct_state, self.root, 'send', token)
        access.assert_not_called()
        self.assertEqual(self.client.attempt_state(draft), 'not_attempted')
        self.assertEqual(self.post.calls, [])
        self.assertFalse(state['blogger_runtime'].attempts)
        self.assertIn('최종 검수를 완료', direct_state['blogger_error'])
        self.assertNotIn('blogger_approved', direct_state)

    def test_initial_and_rerun_have_zero_external_calls_and_reuse_handles(self):
        runtime = self.app.session_state['blogger_runtime']
        for _ in range(2):
            self.app.run()
        self.assertIs(self.app.session_state['blogger_runtime'],runtime)
        self.assertIs(runtime.client,self.client)
        self.assertIs(runtime.connection,self.connection)
        self.factory.assert_not_called()
        self.assertEqual(self.blogs.calls,[])
        self.assertEqual(self.post.calls,[])

    def test_new_session_does_not_restore_blogger_connection_selection_or_approval(self):
        self.connect()
        self.select()
        self.approve()
        runtime = self.app.session_state['blogger_runtime']
        selection = runtime.selection
        _, binding = ui.current_request(self.app.session_state)
        self.assertTrue(runtime.connection.connected)
        self.assertIsNotNone(selection)
        self.assertEqual(runtime.connection.access_token_for(selection, allow_network=True), TOKEN)

        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertIs(self.app.session_state['blogger_runtime'], runtime)
        self.assertEqual(runtime.selection, selection)
        for key in ('blogger_reviewed', 'blogger_approved'):
            self.assertEqual(self.app.session_state[key], binding)
        self.assertFalse(self.app.button(key='blogger_send').disabled)

        fresh = AppTest.from_string(app_source(self.root))
        for key in ('topic', 'references', 'draft_title', 'draft', 'manual_sources'):
            fresh.session_state[key] = deepcopy(self.app.session_state[key])
        with patch('blogger_ui.BloggerConnection', side_effect=lambda: BloggerConnection(
                flow_factory=self.factory, blogs_transport=self.blogs)), patch(
                    'blogger_ui.BloggerDraftClient', side_effect=lambda: BloggerDraftClient(self.post)):
            fresh.run()
        self.assertFalse(fresh.exception)
        fresh_runtime = fresh.session_state['blogger_runtime']
        self.assertIsNot(fresh_runtime, runtime)
        self.assertIsNot(fresh_runtime.connection, runtime.connection)
        self.assertFalse(fresh_runtime.connection.connected)
        self.assertIsNone(fresh_runtime.config)
        self.assertIsNone(fresh_runtime.selection)
        with self.assertRaises(BloggerOAuthError):
            fresh_runtime.connection.access_token_for(selection, allow_network=True)
        target = next(widget for widget in fresh.selectbox
                      if (widget.key or '').startswith('blogger_target_'))
        self.assertIsNone(target.value)
        for key in ('blogger_reviewed', 'blogger_approved'):
            self.assertEqual(self.app.session_state[key], binding)
            self.assertIsNone(fresh.session_state.get(key))
        self.assertFalse(any(button.key == 'blogger_send' for button in fresh.button))
        self.assertTrue(runtime.connection.connected)
        self.factory.assert_called_once()
        self.assertEqual(len(self.blogs.calls), 1)
        self.assertEqual(self.post.calls, [])

    def test_scope_confirmation_revokes_blogger_consent_without_changing_request(self):
        transition = '함께 내용을 살펴볼까요?'
        self.app.text_area(key='draft').set_value(self.app.session_state['draft'] + '\n' + transition).run()
        self.connect()
        self.select()
        self.approve()
        old, binding = ui.current_request(self.app.session_state)
        group = next(e for e in self.app.expander if e.label.startswith('판단 불확실 문장'))
        next(w for w in group.text_input if w.label == '안내 문장으로 제외하는 사유').set_value('글의 진행을 안내함')
        next(w for w in group.button if w.label == '안내 문장으로 확인').click().run()
        self.assertFalse(self.app.exception)
        new, new_binding = ui.current_request(self.app.session_state)
        self.assertEqual(old.request_sha256, new.request_sha256)
        self.assertNotEqual(binding, new_binding)
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertFalse(self.app.session_state.get('blogger_approved'))
        self.assertFalse(self.app.session_state.get('blogger_reviewed'))
        self.assertEqual(self.post.calls, [])

    def test_stage_gates_exact_preview_single_draft_and_no_approval_side_effects(self):
        self.app.text_input(key='blogger_config_path').set_value(str(self.config_path)).run()
        self.click('blogger_load')
        self.click('blogger_connect')  # Config loading alone is not consent.
        self.factory.assert_not_called()
        self.item('checkbox','blogger_connect_allow_').check().run()
        self.factory.assert_not_called()
        self.click('blogger_connect')
        self.click('blogger_list')
        self.assertEqual(self.blogs.calls,[])
        self.item('checkbox','blogger_list_allow_').check().run()
        self.click('blogger_list')
        self.assertIsNone(self.item('selectbox','blogger_target_').value)
        self.assertFalse(any(b.key=='blogger_send' for b in self.app.button))
        self.select()
        draft,binding = ui.current_request(self.app.session_state)
        self.assertTrue(any(x.value==draft.request_bytes.decode() for x in self.app.code))
        shown=[x.value for x in self.app.text]
        self.assertIn('원고 제목: '+draft.title,shown)
        self.assertIn(draft.copy.text,shown)  # the person sees the publication copy, and exactly that is sent
        self.assertIn('가상 지원금은 10만원입니다. [1]',draft.copy.text)
        self.assertIn(self.source['url'],draft.copy.text)
        self.assertEqual(json.loads(draft.request_bytes)['content'],draft.copy.html)
        self.assertNotIn('자료 ID',draft.request_bytes.decode())
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.complete_final()
        self.assertTrue(any('사람 확인란' in item.value for item in self.app.info))
        self.item('checkbox','blogger_human_').check().run()
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertTrue(any('별도 전송 동의가 필요' in item.value for item in self.app.info))
        self.item('checkbox','blogger_transfer_').check().run()
        before=self.editor()
        self.click('blogger_send')
        self.assertEqual(self.post.calls,[(draft.blog_id,draft.request_bytes,TOKEN)])
        self.assertEqual(self.editor(),before)
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertTrue(any('67890' in s.value and 'DRAFT' in s.value for s in self.app.success))
        self.app.run()
        self.assertTrue(any('이 요청은 이미 시도했습니다' in item.value for item in self.app.warning))
        ui.action(self.app.session_state,self.root,'send',binding)
        self.assertEqual(len(self.post.calls),1)
        self.assertIs(self.app.session_state['blogger_runtime'].client,self.client)

    def test_unavailable_ledger_disables_button_and_direct_callback(self):
        self.connect()
        self.select()
        self.approve()
        _, token = ui.current_request(self.app.session_state)
        with patch.object(self.client._store, 'status', side_effect=AttemptStoreError()):
            self.app.run()
            self.assertFalse(self.app.exception)
            self.assertTrue(self.app.button(key='blogger_send').disabled)
            self.assertTrue(any('원장을 안전하게 확인할 수 없어' in item.value
                                for item in self.app.warning))
            # Call the previously approved action despite the disabled button.
            with patch('streamlit.session_state', self.app.session_state):
                ui.action(self.app.session_state, self.root, 'send', token)
        self.assertFalse(self.post.calls)

    def test_title_body_and_registered_source_changes_revoke_both_checks(self):
        self.connect(); self.select(); self.approve()
        for key,value in [('draft_title','변경 제목'),('draft','변경 원고')]:
            self.app.text_input(key=key).set_value(value).run() if key=='draft_title' else self.app.text_area(key=key).set_value(value).run()
            self.assertIsNone(self.app.session_state.get('blogger_reviewed'))
            self.assertIsNone(self.app.session_state.get('blogger_approved'))
            self.assertFalse(self.item('checkbox','blogger_human_').value)
            self.assertFalse(self.item('checkbox','blogger_transfer_').value)
            self.assertTrue(self.app.button(key='blogger_send').disabled)
            self.assertTrue(any(item.value == ui.RECONFIRMATION_NEEDED for item in self.app.info))
            self.approve()
            self.assertFalse(any(item.value == ui.RECONFIRMATION_NEEDED for item in self.app.info))
        changed=make_source('변경 자료','기관',url=self.source['url'],text='수정된 가상 원문',previous=self.source)
        self.app.session_state['manual_sources']=[changed]
        self.app.run()
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertFalse(self.item('checkbox','blogger_human_').value)
        self.assertEqual(self.post.calls,[])

    def test_changed_preview_notice_renders_without_restoring_approval(self):
        # Execute inside a real Streamlit callback: AppTest's tester-facing
        # session view intentionally lacks the proxy's pop()/callback semantics.
        source=app_source(self.root)+'''
def changed_preview_for_test():
    import blogger_ui
    token=st.session_state['blogger_binding']
    st.session_state['draft']='편집된 가상 원고'
    blogger_ui.action(st.session_state, data_dir.parent, 'review', token)
st.button('가상 이전 확인 콜백', key='test_changed_preview', on_click=changed_preview_for_test)
'''
        self.app=AppTest.from_string(source)
        for key,value in dict(topic='가상 주제',draft_title='가상 제목',draft='가상 원고',
                              manual_sources=[self.source]).items():
            self.app.session_state[key]=value
        self.app.run()
        self.connect(); self.select(); self.approve()
        before=self.editor()
        before['draft']='편집된 가상 원고'
        before['approved_version']=''  # Existing editor-change invalidation policy.
        self.click('test_changed_preview')
        self.assertTrue(any(e.value==ui.CONTENT_CHANGED for e in self.app.error))
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertFalse(self.item('checkbox','blogger_human_').value)
        self.assertFalse(self.item('checkbox','blogger_transfer_').value)
        self.assertEqual(self.editor(),before)
        self.assertEqual(self.post.calls,[])

    def test_blog_change_disconnect_and_reconnect_revoke_selection_keep_client(self):
        self.blogs.result=catalog([dict(id='12345',name='첫 블로그',url='https://example.invalid/'),
                                  dict(id='99999',name='다른 블로그',url='https://other.invalid/')])
        self.connect(); self.select(); self.approve()
        self.item('selectbox','blogger_target_').select('99999').run()
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertFalse(self.item('checkbox','blogger_transfer_').value)
        self.click('blogger_disconnect')
        self.assertIsNone(self.app.session_state['blogger_runtime'].selection)
        self.assertIs(self.app.session_state['blogger_runtime'].client,self.client)
        self.assertEqual(self.post.calls,[])
        self.item('checkbox','blogger_connect_allow_').check().run()
        self.click('blogger_connect')
        self.item('checkbox','blogger_list_allow_').check().run()
        self.click('blogger_list')
        self.assertIsNone(self.item('selectbox','blogger_target_').value)
        self.select()
        self.assertFalse(self.item('checkbox','blogger_human_').value)

    def test_timeout_blocks_all_later_sends_even_after_edit_and_rerun(self):
        self.connect(); self.select(); self.approve()
        self.post.result=TimeoutError(SECRET+' '+TOKEN)
        before=self.editor()
        self.click('blogger_send')
        self.assertEqual(self.editor(),before)
        self.assertTrue(self.app.session_state['blogger_runtime'].uncertain)
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        notices = [item.value for item in self.app.error if '결과 불확정' in item.value]
        self.assertEqual(len(notices), 1)
        self.assertIn('Blogger 관리자에서', notices[0])
        self.assertIn('이 세션의 추가 전송은 차단', notices[0])
        self.assertTrue(any('Blogger 비공개 초안** 결과 불확정' in item.value for item in self.app.markdown))
        self.app.text_area(key='draft').set_value('사용자가 편집한 새 내용').run()
        self.complete_final()
        self.item('checkbox','blogger_human_').check().run()
        self.item('checkbox','blogger_transfer_').check().run()
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertEqual(len(self.post.calls),1)
        self.assertTrue(any('결과 불확정' in e.value for e in self.app.error))

    def test_interrupt_latches_uncertainty_without_automatic_retry(self):
        self.connect(); self.select(); self.approve()
        self.post.result=StopException()
        self.app.button(key='blogger_send').click().run()
        self.app.run()
        self.assertTrue(self.app.session_state['blogger_runtime'].uncertain)
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertEqual(len(self.post.calls),1)

    def test_load_same_work_clears_grants_and_persisted_files_exclude_blogger(self):
        next(b for b in self.app.button if b.label=='새 작업 저장').click().run()
        path=self.root/'data'/self.app.selectbox(key='selected_file').value
        saved=path.read_bytes()
        self.connect(); self.select(); self.approve()
        self.click('원고 저장')  # Manual persistence while OAuth and both checks are live.
        saved=path.read_bytes()
        next(b for b in self.app.button if b.label=='불러오기').click().run()
        self.assertFalse(self.app.exception)
        self.assertIsNone(self.app.session_state.get('blogger_reviewed'))
        self.assertIsNone(self.app.session_state['blogger_runtime'].selection)
        self.assertIs(self.app.session_state['blogger_runtime'].client,self.client)
        self.assertEqual(path.read_bytes(),saved)
        for snapshot in (self.root/'data').rglob('*.json'):
            raw=snapshot.read_text(encoding='utf8')
            for secret in (SECRET,TOKEN,'blogger_runtime','request_bytes','isDraft=true'):
                self.assertNotIn(secret,raw)
        self.assertEqual(self.post.calls,[])

    def test_restore_revokes_grants_preserves_original_snapshot_and_runtime(self):
        self.connect(); self.select(); self.approve()
        from test_recovery import fake_work, OTHER_ID
        work=fake_work(OTHER_ID)
        snap=RecoveryStore(self.root).save(work,expected_sha256=None)
        original=RecoveryStore(self.root).path_for(OTHER_ID).read_bytes()
        next(b for b in self.app.button if b.label=='복구 후보 다시 확인').click().run()
        self.app.selectbox(key='recovery_candidate_selection').select(OTHER_ID).run()
        self.click('recovery_apply')
        self.assertFalse(self.app.exception)
        self.assertEqual(self.app.session_state['draft'],work['원고'])
        self.assertIsNone(self.app.session_state.get('blogger_approved'))
        self.assertIsNone(self.app.session_state['blogger_runtime'].selection)
        self.assertIs(self.app.session_state['blogger_runtime'].client,self.client)
        self.assertFalse(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(RecoveryStore(self.root).path_for(OTHER_ID).read_bytes(),original)
        self.assertEqual(self.post.calls,[])

    def test_auth_error_and_reconnection_do_not_bypass_prior_draft_attempt(self):
        self.connect(); self.select(); self.approve()
        self.post.result=HTTPResponse(401,b'')
        before=self.editor()
        self.click('blogger_send')
        self.assertEqual(self.editor(),before)
        self.assertEqual(self.app.session_state['blogger_runtime'].last_attempt['phase'],'rejected')
        self.click('blogger_disconnect')
        self.item('checkbox','blogger_connect_allow_').check().run()
        self.click('blogger_connect')
        self.item('checkbox','blogger_list_allow_').check().run()
        self.click('blogger_list')
        self.select()
        self.item('checkbox','blogger_human_').check().run()
        self.item('checkbox','blogger_transfer_').check().run()
        self.assertTrue(self.app.button(key='blogger_send').disabled)
        self.assertIs(self.app.session_state['blogger_runtime'].client,self.client)
        self.assertEqual(len(self.post.calls),1)

    def test_connection_and_catalog_failures_preserve_editor_and_do_not_leak(self):
        self.app.checkbox(key='approval').check().run()
        before=self.editor()
        self.flow.failure=RuntimeError(SECRET)
        self.app.text_input(key='blogger_config_path').set_value(str(self.config_path)).run()
        self.click('blogger_load')
        self.item('checkbox','blogger_connect_allow_').check().run()
        self.click('blogger_connect')
        self.assertTrue(any('연결 확인란·OAuth 설정' in item.value for item in self.app.error))
        self.assertEqual(self.editor(),before)
        self.flow.failure=None
        self.item('checkbox','blogger_connect_allow_').check().run()
        self.click('blogger_connect')
        self.blogs.result=HTTPResponse(403,(SECRET+TOKEN).encode())
        self.item('checkbox','blogger_list_allow_').check().run()
        self.click('blogger_list')
        self.assertTrue(any('목록 조회 확인란·현재 계정' in item.value for item in self.app.error))
        self.assertEqual(self.editor(),before)
        visible='\n'.join(str(x.value) for kind in ('text','code','json','error','caption','success','warning')
                           for x in getattr(self.app,kind))
        self.assertNotIn(SECRET,visible)
        self.assertNotIn(TOKEN,visible)
        self.assertEqual(self.post.calls,[])


class BloggerGuardTests(unittest.TestCase):
    def setUp(self):
        install_test_attempt_stores(self)
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/'project'; self.root.mkdir()
        self.post=FakeTransport()
        runtime=ui.BloggerRuntime()
        runtime.connection=BloggerConnection(flow_factory=lambda _:FakeFlow(FakeCredentials()),blogs_transport=FakeBlogs())
        runtime.client=BloggerDraftClient(self.post)
        runtime.connection.connect(CONFIG,allow_network=True)
        runtime.connection.list_blogs(allow_network=True)
        self.state=dict(active_work_id='A',topic='주제',references='가상',draft_title='제목',draft='본문',
                        manual_sources=[],blogger_runtime=runtime)
        ui.synchronize(self.state)
        runtime.selection=runtime.connection.select_blog('12345',user_selected=True)
        self.bind()

    def bind(self):
        draft,self.binding=ui.current_request(self.state)
        self.state.update(blogger_binding=self.binding,blogger_preview_sha256=draft.request_sha256,
                          blogger_reviewed=self.binding,blogger_approved=self.binding)

    def test_confirmed_editor_change_review_and_approve_show_reconfirmation(self):
        for name in ('review','approve'):
            with self.subTest(name=name):
                self.bind()
                self.state['draft'] += ' 변경'
                before=deepcopy({k:self.state[k] for k in ('draft','draft_title','manual_sources')})
                ui.action(self.state,self.root,name,self.binding)
                self.assertEqual(self.state['blogger_error'],ui.CONTENT_CHANGED)
                self.assertNotIn('blogger_reviewed',self.state)
                self.assertNotIn('blogger_approved',self.state)
                self.assertEqual({k:self.state[k] for k in before},before)
                self.assertEqual(self.post.calls,[])

    def test_confirmed_cited_source_change_requires_reconfirmation(self):
        source=make_source('자료','기관',url='https://source.invalid',text='가상 원문')
        self.state.update(manual_sources=[source],draft='본문입니다 [자료 ID: '+source['source_id']+'].')
        ui.synchronize(self.state)
        for name in ('review','approve'):
            with self.subTest(name=name):
                self.bind()
                self.state['manual_sources']=[dict(self.state['manual_sources'][0],title='바뀐 제목 '+name)]
                ui.action(self.state,self.root,name,self.binding)
                self.assertEqual(self.state['blogger_error'],ui.CONTENT_CHANGED)
                self.assertNotIn('blogger_approved',self.state)
                self.assertEqual(self.post.calls,[])

    def test_unknown_token_or_inconsistent_binding_keeps_generic_protection(self):
        for name in ('review','approve'):
            for change in ('token','binding','missing_hash','invalid_hash'):
                with self.subTest(name=name,change=change):
                    self.bind()
                    token=self.binding
                    if change=='token': token='0'*64
                    elif change=='binding': self.state['blogger_binding']='0'*64
                    elif change=='missing_hash': self.state.pop('blogger_preview_sha256')
                    else: self.state['blogger_preview_sha256']='invalid'
                    self.state['blogger_binding']='0'*64 if change in ('missing_hash','invalid_hash') else self.state['blogger_binding']
                    ui.action(self.state,self.root,name,token)
                    self.assertIn('작업을 실행하지 못했습니다',self.state['blogger_error'])
                    self.assertEqual(self.post.calls,[])

    def test_binding_only_change_does_not_claim_content_changed(self):
        # Catalog/session binding changes alone do not prove changed request bytes.
        self.state['references']='바뀐 참고 메모'
        ui.synchronize(self.state)
        self.state['blogger_binding']=self.binding
        ui.action(self.state,self.root,'review',self.binding)
        self.assertIn('작업을 실행하지 못했습니다',self.state['blogger_error'])
        self.assertEqual(self.post.calls,[])

    def test_request_exception_is_not_hidden_by_content_change_notice(self):
        for error in (BloggerOAuthError(),ValueError('synthetic')):
            with self.subTest(error=type(error).__name__):
                self.bind()
                with patch.object(ui,'current_request',side_effect=error):
                    ui.action(self.state,self.root,'review',self.binding)
                self.assertNotEqual(self.state['blogger_error'],ui.CONTENT_CHANGED)
                self.assertEqual(self.post.calls,[])

    def test_send_mismatch_still_uses_original_protection(self):
        self.bind()
        self.state['blogger_binding']='0'*64
        ui.action(self.state,self.root,'send',self.binding)
        self.assertIn('작업을 실행하지 못했습니다',self.state['blogger_error'])
        self.assertNotIn('blogger_approved',self.state)
        self.assertEqual(self.post.calls,[])

    def test_stale_callback_before_render_never_calls_and_A_B_A_never_revives_grants(self):
        self.state['draft']='새 내용'
        ui.action(self.state,self.root,'send',self.binding)
        self.assertEqual(self.post.calls,[])
        for work in ('B','A'):
            self.state['active_work_id']=work
            ui.synchronize(self.state)
            self.assertNotIn('blogger_approved',self.state)
        self.assertIs(self.state['blogger_runtime'].client._transport,self.post)

    def test_a_new_day_needs_new_consent_and_never_resends_the_same_post(self):
        self.state['blogger_final_review']=approval=('가상 검수',)
        with patch.object(ui,'_check_final_review',return_value=True):
            tomorrow=publication.today()+timedelta(days=1)
            with patch('publication.today',return_value=tomorrow):
                ui.action(self.state,self.root,'send',self.binding)  # consent was for today's copy
                self.assertEqual(self.post.calls,[])
                self.assertNotIn('blogger_approved',self.state)
            self.bind()
            ui.action(self.state,self.root,'send',self.binding)
            self.assertEqual(len(self.post.calls),1)
            self.assertEqual(self.state['blogger_runtime'].last_attempt['phase'],'succeeded')
            with patch('publication.today',return_value=tomorrow):
                draft,_=ui.current_request(self.state)
                self.assertNotEqual(draft.request_bytes,self.post.calls[0][1])
                self.bind()
                ui.action(self.state,self.root,'send',self.binding)
            self.assertIn('작업을 실행하지 못했습니다',self.state['blogger_error'])
        self.assertEqual(len(self.post.calls),1)
        self.assertEqual(self.state['blogger_final_review'],approval)

    def test_unknown_citation_stops_the_preview(self):
        self.state['draft']='본문입니다 [자료 ID: 없는 자료].'
        with self.assertRaisesRegex(ValueError,'등록 자료에 없는 자료 ID'):
            ui.current_request(self.state)

    def test_all_callbacks_blocked_during_incomplete_restore(self):
        self.state[RESTORE_TRANSACTION]=RestoreTransaction('blocked')
        for action in ('load','connect','list','select','review','approve','send','disconnect','path'):
            with patch('streamlit.stop',side_effect=StopException()),self.assertRaises(StopException):
                ui.action(self.state,self.root,action,self.binding)
        self.assertEqual(self.post.calls,[])

    def test_runtime_is_not_in_restore_journal_and_failed_restore_cannot_revive_grants(self):
        from recovery_restore import apply_session_patch
        runtime=self.state['blogger_runtime']
        class FailOnce(dict):
            failed=False
            def __setitem__(self,key,value):
                if key=='draft' and not self.failed:
                    self.failed=True
                    raise ValueError('synthetic apply failure')
                super().__setitem__(key,value)
        state=FailOnce(self.state)
        ui.reset_work(state)
        with self.assertRaises(ValueError):
            apply_session_patch(state,{'active_work_id':'new','draft':'restored'},[])
        self.assertIs(state['blogger_runtime'],runtime)
        self.assertNotIn('blogger_approved',state)
        self.assertEqual(state['draft'],self.state['draft'])
        self.assertEqual(state[RESTORE_TRANSACTION].phase,'rolled_back')
        self.assertEqual(self.post.calls,[])

    def test_local_config_bounds_duplicates_and_project_path_rejected(self):
        path=Path(self.tmp.name)/'config.json'
        for raw in (b'\xff',b'{"installed":{},"installed":{}}',b'x'*(ui.MAX_CONFIG_BYTES+1),b'['*2000):
            path.write_bytes(raw)
            with self.assertRaises(BloggerOAuthError):
                ui.load_config(str(path),self.root)
        path.write_text(json.dumps(CONFIG),encoding='utf8')
        self.assertEqual(ui.load_config(str(path),self.root)['installed']['client_id'],CONFIG['installed']['client_id'])
        internal=self.root/'local.json'; internal.write_text(json.dumps(CONFIG))
        with self.assertRaises(BloggerOAuthError):
            ui.load_config(str(internal),self.root)
        link=Path(self.tmp.name)/'link.json'
        try:
            link.symlink_to(path)
        except OSError:
            self.skipTest('This Windows account cannot create symlinks.')
        with self.assertRaises(BloggerOAuthError):
            ui.load_config(str(link),self.root)
