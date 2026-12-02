"""Session integration uses temporary virtual documents and fake API only."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openai_budget_fixture import use_budget
from openai_work import APPROVAL_KEY
from app_test_support import prepared_app, app_source
from manual_sources import make_source
from recovery_restore import RestoreTransaction, RESTORE_TRANSACTION, apply_session_patch
from streamlit.runtime.scriptrunner_utils.exceptions import StopException
import semantic_session as ss
from semantic_review import parse_response
from test_semantic_review import response_data,envelope,DRAFT,MODEL


class SessionTests(unittest.TestCase):
    def setUp(self):
        use_budget(self)
        env=patch.dict(os.environ,{'OPENAI_REVIEW_MODEL':MODEL,'OPENAI_API_KEY':'FAKE-ONLY'});env.start();self.addCleanup(env.stop)
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.state=dict(active_work_id='A',draft=DRAFT,draft_title='가상 제목',manual_sources=[make_source('자료 제목','가상 기관',text=DRAFT)],approval=True,approved_version='old',verification=['old'],draft_revision_history=[],editing_work=('virtual.json','A'),selected_file='virtual.json')
        ss.synchronize(self.state);ss.action(self.state,self.root,'local')
        self.select()

    def select(self):
        e=self.state['semantic_epoch'];s=self.state['semantic_review']['sentences'][0]
        self.state['semantic_mode_'+e]='OpenAI 실제 외부 전송'
        self.state['semantic_claims_'+e]=[s['sentence_id']]
        self.state['semantic_candidates_'+e+'_'+s['sentence_id']]=[s['candidates'][0]['candidate']['candidate_id']]

    def consent(self):
        ss.action(self.state,self.root,'preview')
        self.state['semantic_consent_'+self.state['semantic_consent_epoch']]=True
        ss.action(self.state,self.root,'consent')

    def fake_response(self,*args):return envelope(response_data(ss.prepare_current(self.state,self.root)))

    def test_default_and_no_consent_never_calls(self):
        with patch('openai_review.post_response') as post:
            ss.action(self.state,self.root,'execute')
            post.assert_not_called()
        self.assertNotIn('semantic_result',self.state)

    def test_preview_exact_content_consent_success_ack_does_not_change_editor(self):
        old={k:deepcopy(v) for k,v in self.state.items() if not k.startswith('semantic_') and k != APPROVAL_KEY}
        self.consent();p=self.state['semantic_preview'];body=json.loads(p['body'])
        self.assertEqual(body['model'],MODEL)
        self.assertEqual(p['input']['draft_title'],'가상 제목')
        c=p['input']['claims'][0]['candidates'][0]
        self.assertEqual(c['source_title'],'자료 제목')
        self.assertEqual(c['context']['text'],DRAFT)
        with patch('openai_review.post_response',side_effect=self.fake_response) as post:
            ss.action(self.state,self.root,'execute');ss.action(self.state,self.root,'execute')
            self.assertEqual(post.call_count,1)
        result=self.state['semantic_result'];ss.action(self.state,self.root,'ack',result['request_revision'])
        self.assertEqual(self.state['semantic_ack_revision'],result['request_revision'])
        self.assertEqual(old,{k:v for k,v in self.state.items() if not k.startswith('semantic_') and k != APPROVAL_KEY})
        self.assertFalse(result['publication_ready'])

    def test_content_model_work_changes_and_A_B_A_clear_all_previous_state(self):
        for key,value in [('draft',DRAFT+'추가'),('draft_title','다른 제목'),('active_work_id','B')]:
            state=deepcopy(self.state);self.consent()
            self.state[key]=value
            self.assertFalse(ss.synchronize(self.state))
            self.assertNotIn('semantic_preview',self.state)
            self.assertNotIn('semantic_consent_revision',self.state)
            self.state=state
        e=self.state['semantic_epoch'];self.consent()
        with patch.dict(os.environ,{'OPENAI_REVIEW_MODEL':'gpt-6-luna'}):self.assertFalse(ss.synchronize(self.state))
        self.state['active_work_id']='B';ss.synchronize(self.state)
        self.state['active_work_id']='A';ss.synchronize(self.state)
        self.assertNotEqual(e,self.state['semantic_epoch'])
        self.assertNotIn('semantic_review',self.state)

    def test_source_selection_and_context_change_clear_consent(self):
        self.consent();self.state['manual_sources'][0]['publisher']='수정 기관';ss.synchronize(self.state)
        self.assertNotIn('semantic_consent_revision',self.state)
        # A callback invalidates before the next request, without changing legacy selections.
        ss.action(self.state,self.root,'local');self.select();self.consent()
        self.state['evidence_candidates']={'selections':{'legacy':'unchanged'}}
        ss.action(self.state,self.root,'changed')
        self.assertNotIn('semantic_preview',self.state)
        self.assertEqual(self.state['evidence_candidates']['selections'],{'legacy':'unchanged'})

    def test_failure_requires_explicit_new_preview_and_consent(self):
        old={k:deepcopy(v) for k,v in self.state.items() if not k.startswith('semantic_') and k != APPROVAL_KEY}
        self.consent()
        with patch('openai_review.post_response',side_effect=TimeoutError('private')) as post:
            ss.action(self.state,self.root,'execute');ss.action(self.state,self.root,'execute')
            self.assertEqual(post.call_count,1)
        self.assertEqual(self.state['semantic_attempt']['phase'],'failed')
        self.assertNotIn('semantic_result',self.state)
        ss.action(self.state,self.root,'retry')
        self.assertNotIn('semantic_consent_revision',self.state)
        self.assertNotIn('semantic_preview',self.state)
        self.assertTrue(self.state['approval'])
        self.assertEqual(old,{k:v for k,v in self.state.items() if not k.startswith('semantic_') and k != APPROVAL_KEY})

    def test_interrupted_execution_latches_running_and_blocks_callback_retry(self):
        self.consent()
        with patch('openai_review.post_response',side_effect=StopException()) as post:
            with self.assertRaises(StopException):ss.action(self.state,self.root,'execute')
            ss.action(self.state,self.root,'execute');ss.action(self.state,self.root,'retry')
            self.assertEqual(post.call_count,1)
        self.assertEqual(self.state['semantic_attempt']['phase'],'running')

    def test_restore_incomplete_blocks_every_action_and_patch_resets_keys_atomically(self):
        self.consent();before=deepcopy(self.state)
        self.state[RESTORE_TRANSACTION]=RestoreTransaction('blocked')
        for name in ('preview','execute','ack','retry','local','consent'):
            with patch('streamlit.stop',side_effect=StopException()),self.assertRaises(StopException):
                ss.action(self.state,self.root,name)
        del self.state[RESTORE_TRANSACTION]
        self.assertEqual(self.state,before)
        apply_session_patch(self.state,{'active_work_id':'restored'},[k for k in self.state if k.startswith('semantic_')])
        self.assertNotIn('semantic_preview',self.state)
        ss.synchronize(self.state);self.assertNotIn('semantic_review',self.state)

    def test_uncertain_retry_consumes_old_consent_without_auto_post(self):
        self.consent()
        self.state['semantic_attempt']={'phase':'uncertain'}
        with patch('openai_review.post_response') as post:
            ss.action(self.state,self.root,'execute')
            ss.action(self.state,self.root,'retry')
            self.assertNotIn('semantic_consent_revision',self.state)
            ss.action(self.state,self.root,'execute')
            ss.action(self.state,self.root,'preview')
            ss.action(self.state,self.root,'execute')
            post.assert_not_called()

    def test_failed_attempt_survives_mode_selection_and_context_changes(self):
        self.consent();self.state['semantic_attempt']={'phase':'failed'}
        e=self.state['semantic_epoch']
        with patch('openai_review.post_response') as post:
            for key,value in [('semantic_mode_'+e,'외부 전송 꺼짐 (기본)'),
                              ('semantic_mode_'+e,'OpenAI 실제 외부 전송'),
                              ('semantic_radius_'+e,400)]:
                self.state[key]=value;ss.action(self.state,self.root,'changed')
                ss.action(self.state,self.root,'execute')
            sid=next(iter(self.state['semantic_review']['sentences']))['sentence_id']
            self.state['semantic_candidates_'+e+'_'+sid]=[]
            ss.action(self.state,self.root,'changed');ss.action(self.state,self.root,'execute')
            post.assert_not_called()
        self.assertEqual(self.state['semantic_attempt']['phase'],'failed')

    def test_preflight_provenance_or_revision_failure_preserves_editor_no_post(self):
        for failure in ('provenance','revision'):
            self.consent()
            before={k:deepcopy(v) for k,v in self.state.items() if not k.startswith('semantic_') and k != APPROVAL_KEY}
            with patch('openai_review.post_response') as post:
                if failure=='provenance':
                    with patch('openai_review.check_web_provenance',return_value={'status':'error'}):
                        ss.action(self.state,self.root,'execute')
                else:
                    self.state['semantic_radius_'+self.state['semantic_epoch']]=400
                    ss.action(self.state,self.root,'execute')
                post.assert_not_called()
            self.assertEqual(before,{k:v for k,v in self.state.items() if not k.startswith('semantic_') and k != APPROVAL_KEY})

    def test_provenance_error_cannot_be_disabled_by_ui(self):
        with patch('openai_review.check_web_provenance',return_value={'status':'error'}),patch('openai_review.post_response') as post:
            ss.action(self.state,self.root,'preview')
            self.assertNotIn('semantic_preview',self.state)
            ss.action(self.state,self.root,'execute');post.assert_not_called()


class ReviewUITests(unittest.TestCase):
    def setUp(self):
        use_budget(self)
        env=patch.dict(os.environ,{'OPENAI_REVIEW_MODEL':MODEL,'OPENAI_API_KEY':'FAKE'});env.start();self.addCleanup(env.stop)
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.app=prepared_app(app_source(self.root),topic='가상 주제',draft=DRAFT,draft_title='가상 원고 제목')
        self.app.session_state['manual_sources']=[make_source('가상 자료 제목','기관',text=DRAFT)]
        self.app.run()

    def click(self,label):
        next(b for b in self.app.button if b.label==label).click().run()
        self.assertFalse(self.app.exception)

    def preview(self):
        self.click('4A 로컬 검토 실행');e=self.app.session_state['semantic_epoch']
        self.app.radio(key='semantic_mode_'+e).set_value('OpenAI 실제 외부 전송').run()
        s=self.app.session_state['semantic_review']['sentences'][0]
        self.app.multiselect(key='semantic_claims_'+e).set_value([s['sentence_id']]).run()
        self.app.multiselect(key='semantic_candidates_'+e+'_'+s['sentence_id']).set_value([s['candidates'][0]['candidate']['candidate_id']]).run()
        self.click('실제 전송 미리보기 생성')

    def test_default_zero_calls_preview_complete_and_execute_once(self):
        with patch('openai_review.post_response') as post:
            self.app.run();self.click('4A 로컬 검토 실행');post.assert_not_called()
        self.preview()
        texts='\n'.join(t.value for t in self.app.text)
        for content in ('가상 원고 제목','가상 자료 제목',DRAFT):self.assertIn(content,texts)
        self.assertTrue(next(b for b in self.app.button if b.label=='AI 의미 대조 실행').disabled)
        key='semantic_consent_'+self.app.session_state['semantic_consent_epoch']
        self.assertFalse(self.app.checkbox(key=key).value)
        self.app.checkbox(key=key).check().run()
        p=self.app.session_state['semantic_preview']
        with patch('openai_review.post_response',return_value=envelope(response_data(p))) as post:
            self.click('AI 의미 대조 실행');self.app.run();self.assertEqual(post.call_count,1)
        self.click('이 결과를 사람이 확인함 (승인 아님)')
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_interrupted_attempt_becomes_uncertain_without_retry(self):
        self.preview()
        self.app.session_state['semantic_attempt']={'phase':'running'}
        with patch('openai_review.post_response') as post:
            self.app.run();self.assertFalse(self.app.exception);post.assert_not_called()
        self.assertEqual(self.app.session_state['semantic_attempt']['phase'],'uncertain')
        notices = [item.value for item in self.app.error
                   if item.value.startswith('AI 의미 검토 처리 여부를 확인할 수 없음')]
        self.assertEqual(len(notices), 1)
        self.assertIn('자동 재시도하지 않으며 새 요청에는 별도 동의가 필요합니다.', notices[0])
        self.assertNotIn('semantic_consent_revision',self.app.session_state._state.filtered_state)

    def test_edit_clears_widget_choices_and_result_state(self):
        self.preview();e=self.app.session_state['semantic_epoch']
        self.app.text_area(key='draft').set_value(DRAFT+'변경').run()
        self.assertNotEqual(e,self.app.session_state['semantic_epoch'])
        self.assertNotIn('semantic_preview',self.app.session_state._state.filtered_state)

    def test_manual_save_load_and_recovery_payload_omit_semantic_state(self):
        self.preview();self.click('새 작업 저장')
        paths=list((self.root/'data').glob('*.json'));self.assertEqual(len(paths),1)
        data=json.loads(paths[0].read_text(encoding='utf-8'))
        self.assertNotIn('semantic_',json.dumps(data))
        for p in (self.root/'data/private/recovery').glob('*.json'):
            self.assertNotIn('semantic_',p.read_text(encoding='utf-8'))
        self.assertNotIn('semantic_preview',self.app.session_state._state.filtered_state)

    def test_load_same_work_clears_old_preview_and_widget_keys(self):
        self.click('새 작업 저장');self.preview()
        epoch=self.app.session_state['semantic_epoch']
        self.click('불러오기')
        self.assertNotEqual(epoch,self.app.session_state['semantic_epoch'])
        self.assertNotIn('semantic_preview',self.app.session_state._state.filtered_state)

    def test_actual_restore_clears_semantic_keys_and_preserves_original_snapshot(self):
        from test_recovery_discovery import seed
        # Existing UI session has only virtual autosave data; add one separate candidate.
        snap=seed(self.root)
        path=self.root/'data/private/recovery'/(snap.work['work_id']+'.json')
        before=path.read_bytes()
        self.preview()
        self.click('복구 후보 다시 확인')
        self.app.session_state['recovery_candidate_selection']=snap.work['work_id']
        self.app.run()
        self.click('선택한 후보를 새 미저장 작업으로 복구')
        self.assertNotIn('semantic_preview',self.app.session_state._state.filtered_state)
        self.assertNotIn('semantic_review',self.app.session_state._state.filtered_state)
        self.assertEqual(path.read_bytes(),before)
        self.assertFalse(self.app.session_state['publication_ready'])
