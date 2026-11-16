"""Contract tests with virtual documents/responses; not model-accuracy tests."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from claim_review import review_claims
from manual_sources import make_source, text_hash
import semantic_review as sr

MODEL='gpt-4.1-mini'
DRAFT='지원 금액은 100만원입니다.'


def fixture(texts=None,draft=DRAFT):
    rows=[make_source('가상 자료 안내','가상 기관',text=t) for t in (texts or [DRAFT,'지원 금액은 80만원입니다.'])]
    review=review_claims(draft,rows)
    selection={s['sentence_id']:[c['candidate']['candidate_id'] for c in s['candidates'][:3]] for s in review['sentences'][:3]}
    return review,rows,selection


def prepare(review,rows,selection,draft=DRAFT,**kw):
    return sr.build_request(review,draft,rows,selections=selection,model=kw.pop('model',MODEL),**kw)


def response_data(prepared,outcome='supports_in_context'):
    claims=prepared['input']['claims']
    refs={(s['sentence_id'],c['candidate_id']):c for s in claims for c in s['candidates']}
    def quote(c):
        w=c['context']
        return dict(candidate_id=c['candidate_id'],source_id=c['source_id'],start=w['start'],end=w['end'],text=w['text'])
    assessments=[dict(sentence_id=sid,candidate_id=cid,outcome=outcome,
                      missing_dimensions=['conditions'] if outcome=='omits_qualifications' else [],
                      citations=[quote(c)],reason='가상 의미 대조 결과') for (sid,cid),c in refs.items()]
    pairs=[dict(**p,business_relation='undetermined',scope_relation='undetermined',content_relation='undetermined',
                citations=[quote(refs[(p['sentence_id'],p[k])]) for k in ('left_candidate_id','right_candidate_id')],
                reason='동일 사업·조건 여부는 확인 필요') for p in prepared['input']['source_pairs']]
    return dict(version=1,input_revision=prepared['input']['input_revision'],assessments=assessments,source_relations=pairs)


def envelope(data):
    return json.dumps(dict(status='completed',output=[dict(type='message',role='assistant',status='completed',
                      content=[dict(type='output_text',text=json.dumps(data,ensure_ascii=False))])]),ensure_ascii=False).encode()


class SemanticTests(unittest.TestCase):
    def setUp(self):
        self.review,self.rows,self.selection=fixture()
        self.prepared=prepare(self.review,self.rows,self.selection)

    def test_wire_schema_safety_and_no_unselected_original_fields(self):
        payload=json.loads(self.prepared['body']);data=self.prepared['input']
        self.assertTrue(payload['text']['format']['strict'])
        self.assertEqual(payload['text']['format']['type'],'json_schema')
        self.assertIs(payload['store'],False)
        self.assertEqual(payload['max_output_tokens'],4000)
        self.assertLessEqual(len(self.prepared['body']),64*1024)
        self.assertNotIn('verification',data)
        self.assertNotIn('url',payload['input'][0]['content'][0]['text'])
        self.assertNotIn('registered_at',payload['input'][0]['content'][0]['text'])
        for s in data['claims']:
            self.assertEqual(DRAFT[s['start']:s['end']],s['text'])
            for c in s['candidates']:
                row=next(r for r in self.rows if r['source_id']==c['source_id'])
                for k in ('excerpt','context'):
                    w=c[k];self.assertEqual(row['text'][w['start']:w['end']],w['text'])
                self.assertEqual(c['context']['radius'],120)

    def test_explicit_wide_window_changes_consent_and_omits_unselected_text(self):
        text='서문'*300+'\n'+DRAFT+'\n'+'배경'*300
        review,rows,selection=fixture([text])
        # Select only exact amount seed, not other lexical matches.
        s=review['sentences'][0];c=next(c for c in s['candidates'] if c['candidate']['excerpt']==DRAFT)
        selection={s['sentence_id']:[c['candidate']['candidate_id']]}
        narrow=prepare(review,rows,selection);wide=prepare(review,rows,selection,context_radius=400)
        self.assertNotEqual(narrow['request_revision'],wide['request_revision'])
        self.assertNotIn(text,narrow['body'].decode())
        self.assertNotIn('storage_path',narrow['body'].decode())
        self.assertGreater(len(wide['input']['claims'][0]['candidates'][0]['context']['text']),
                           len(narrow['input']['claims'][0]['candidates'][0]['context']['text']))

    def test_compare_pairs_not_limited_to_4a_numeric_conflicts(self):
        review,rows,selection=fixture([DRAFT,DRAFT])
        self.assertEqual(review['sentences'][0]['source_conflicts'],[])
        p=prepare(review,rows,selection)
        self.assertEqual(len(p['input']['source_pairs']),1)
        result=sr.parse_response(envelope(response_data(p)),p)
        self.assertEqual(result['ai_result']['source_relations'][0]['business_relation'],'undetermined')

    def test_limits_selection_and_invalid_context(self):
        sid=next(iter(self.selection));cid=self.selection[sid][0]
        for selection in ({}, {sid:[cid]*4},{sid:[cid,cid]},{'unknown':[]},{sid:['unknown']},{sid:[]}):
            with self.subTest(selection=selection),self.assertRaises(sr.SemanticReviewError):
                prepare(self.review,self.rows,selection)
        for radius in (0,True,121,401):
            with self.assertRaises(sr.SemanticReviewError):prepare(self.review,self.rows,self.selection,context_radius=radius)
        for model in ('','unknown-model','gpt-4.1-mini\n'):
            with self.assertRaises(sr.SemanticReviewError):prepare(self.review,self.rows,self.selection,model=model)
        draft='\n'.join([DRAFT]*4);review,rows,_=fixture(draft=draft)
        selection={s['sentence_id']:[c['candidate']['candidate_id'] for c in s['candidates'][:1]] for s in review['sentences']}
        with self.assertRaises(sr.SemanticReviewError):prepare(review,rows,selection,draft)

    def test_maximum_three_claims_three_candidates_and_pairs(self):
        draft='\n'.join([DRAFT]*3);review,rows,selection=fixture([DRAFT]*3,draft)
        p=prepare(review,rows,selection,draft)
        self.assertEqual(len(p['input']['claims']),3)
        self.assertTrue(all(len(s['candidates'])==3 for s in p['input']['claims']))
        self.assertEqual(len(p['input']['source_pairs']),9)
        self.assertIs(sr.parse_response(envelope(response_data(p)),p)['publication_ready'],False)

    def test_no_candidates_are_local_only(self):
        review,rows,selection=fixture(draft='해양 생태계를 연구합니다.')
        p=prepare(review,rows,selection,'해양 생태계를 연구합니다.')
        self.assertEqual(p['input']['claims'],[])
        self.assertEqual(p['local_results'][0]['outcome'],'insufficient_evidence')

    def test_stale_draft_sources_and_tampered_review_rejected(self):
        for draft,rows in ((DRAFT+'추가',self.rows),(DRAFT,[])):
            with self.assertRaises(sr.SemanticReviewError):prepare(self.review,rows,self.selection,draft)
        changed=deepcopy(self.rows);changed[0]['text']+='변경';changed[0]['sha256']=text_hash(changed[0]['text'])
        with self.assertRaises(sr.SemanticReviewError):prepare(self.review,changed,self.selection)
        changed=deepcopy(self.review);changed['sentences'][0]['candidates'][0]['candidate']['excerpt']='변조'
        with self.assertRaises(sr.SemanticReviewError):prepare(changed,self.rows,self.selection)

    def test_wire_overflow_including_schema_and_instruction_is_not_truncated(self):
        before=deepcopy(self.rows)
        with patch.object(sr,'INSTRUCTIONS','가'*25000):
            with self.assertRaises(sr.SemanticReviewError):prepare(self.review,self.rows,self.selection)
        self.assertEqual(self.rows,before)

    def test_changed_instructions_schema_model_selections_invalidate_version(self):
        version=self.prepared['request_revision']
        with patch.object(sr,'INSTRUCTIONS',sr.INSTRUCTIONS+'추가'):
            self.assertNotEqual(prepare(self.review,self.rows,self.selection)['request_revision'],version)
        schema=sr.response_schema();schema['properties']['version']['enum']=[2]
        with patch.object(sr,'response_schema',return_value=schema):
            self.assertNotEqual(prepare(self.review,self.rows,self.selection)['request_revision'],version)
        self.assertNotEqual(prepare(self.review,self.rows,self.selection,model='gpt-6-luna')['request_revision'],version)
        s=deepcopy(self.selection);s[next(iter(s))].pop()
        self.assertNotEqual(prepare(self.review,self.rows,s)['request_revision'],version)

    def test_all_outcomes_are_unverified_and_inputs_immutable(self):
        before=deepcopy((self.review,self.rows,self.selection,self.prepared))
        for outcome in sr.OUTCOMES:
            result=sr.parse_response(envelope(response_data(self.prepared,outcome)),self.prepared)
            self.assertEqual(result['status'],'needs_review')
            self.assertIs(result['human_review_required'],True)
            self.assertIs(result['publication_ready'],False)
            self.assertEqual(sr.validate_result(result,self.prepared),result)
        self.assertEqual((self.review,self.rows,self.selection,self.prepared),before)

    def test_fake_semantic_cases_do_not_prove_model_accuracy(self):
        for text,outcome in [('청년 대상 조건에 따라 지원 금액은 100만원입니다.','omits_qualifications'),
                             ('지원 금액은 100만원이 아닙니다.','contradicts_in_context'),
                             ('2025년 지원 금액은 100만원입니다.','undetermined'),
                             ('가상바다사업 지원 금액은 100만원입니다.','insufficient_evidence')]:
            with self.subTest(text=text):
                review,rows,selection=fixture([text]);p=prepare(review,rows,selection)
                self.assertTrue(p['input']['claims'])
                data=response_data(p,outcome);result=sr.parse_response(envelope(data),p)
                self.assertEqual(result['ai_result']['assessments'][0]['outcome'],outcome)
                self.assertIs(result['publication_ready'],False)

    def test_unknown_extra_missing_duplicate_assessments_and_statuses_rejected(self):
        data=response_data(self.prepared)
        for mutate in (lambda d:d.update(verified=True),lambda d:d.update(publication_ready=True),
                       lambda d:d.update(assessments=[]),lambda d:d['assessments'].append(deepcopy(d['assessments'][0])),
                       lambda d:d['assessments'][0].update(candidate_id='unknown'),
                       lambda d:d['assessments'][0].update(sentence_id='unknown'),
                       lambda d:d['assessments'][0].update(outcome='verified'),
                       lambda d:d['assessments'][0].pop('reason'),
                       lambda d:d.update(version=True),lambda d:d.update(input_revision='wrong')):
            d=deepcopy(data);mutate(d)
            with self.subTest(mutate=mutate),self.assertRaises(sr.SemanticReviewError):sr.parse_response(envelope(d),self.prepared)

    def test_wrong_citation_identity_offsets_text_and_untransmitted_quote_rejected(self):
        for updates in ({'source_id':'invented'},{'candidate_id':'invented'},{'text':'invented'},
                        {'start':True},{'start':-1},{'end':99999}):
            data=response_data(self.prepared);data['assessments'][0]['citations'][0].update(updates)
            with self.subTest(updates=updates),self.assertRaises(sr.SemanticReviewError):sr.parse_response(envelope(data),self.prepared)
        data=response_data(self.prepared);data['assessments'][0]['citations']=[]
        with self.assertRaises(sr.SemanticReviewError):sr.parse_response(envelope(data),self.prepared)

    def test_real_but_untransmitted_quote_and_changed_title_are_rejected(self):
        text='비공개 서문'*100+'\n'+DRAFT+'\n'+'끝'*500
        review,rows,_=fixture([text])
        s=review['sentences'][0];c=next(c for c in s['candidates'] if c['candidate']['excerpt']==DRAFT)
        selection={s['sentence_id']:[c['candidate']['candidate_id']]}
        p=prepare(review,rows,selection)
        data=response_data(p);data['assessments'][0]['citations'][0].update(start=0,end=6,text=text[:6])
        with self.assertRaises(sr.SemanticReviewError):sr.parse_response(envelope(data),p)
        with self.assertRaises(sr.SemanticReviewError):
            sr.build_request(review,DRAFT,rows,'변경된 제목',selections=selection,model=MODEL)

    def test_pair_requires_both_citations_complete_keys_and_matching_scopes(self):
        for mutate in (lambda d:d.update(source_relations=[]),
                       lambda d:d['source_relations'].append(deepcopy(d['source_relations'][0])),
                       lambda d:d['source_relations'][0].update(citations=[d['source_relations'][0]['citations'][0]]*2),
                       lambda d:d['source_relations'][0].update(content_relation='potential_conflict'),
                       lambda d:d['source_relations'][0].update(left_candidate_id='unknown')):
            data=response_data(self.prepared);mutate(data)
            with self.assertRaises(sr.SemanticReviewError):sr.parse_response(envelope(data),self.prepared)
        data=response_data(self.prepared);data['source_relations'][0].update(business_relation='same',scope_relation='same',content_relation='potential_conflict')
        self.assertIs(sr.parse_response(envelope(data),self.prepared)['publication_ready'],False)

    def test_duplicate_keys_oversize_deep_json_refusal_incomplete_and_tool_rejected(self):
        data=response_data(self.prepared);valid=envelope(data)
        bad=[b'{"status":"completed","status":"completed"}',b'x'*(256*1024+1),
             b'['*25+b']'*25,b'NaN',b'\xff']
        for change in ({'status':'incomplete'},{'error':{}},{'incomplete_details':{}},
                       {'output':[{'type':'refusal'}]},{'output':[{'type':'function_call'}]},
                       {'output':[]}):
            e=json.loads(valid);e.update(change);bad.append(json.dumps(e).encode())
        for text in ('{"version":1,"version":1}', ' '* (sr.MAX_SEMANTIC_BYTES+1)):
            e=json.loads(valid);e['output'][0]['content'][0]['text']=text;bad.append(json.dumps(e).encode())
        e=json.loads(valid);e['output'][0]['content'].append({'type':'refusal'});bad.append(json.dumps(e).encode())
        for raw in bad:
            with self.subTest(raw_length=len(raw)),self.assertRaises(sr.SemanticReviewError):sr.parse_response(raw,self.prepared)

    def test_invalid_utf8_direct_call_uses_fixed_safe_error(self):
        import traceback
        before=deepcopy((self.prepared,self.review,self.rows))
        for raw in (b'\xff',b'\xe3\x81',b'FAKE-PRIVATE-RESPONSE\xff'):
            with self.subTest(raw_length=len(raw)):
                with self.assertRaises(sr.SemanticReviewError) as caught:
                    sr.parse_response(raw,self.prepared)
                error=caught.exception
                self.assertIs(type(error),sr.SemanticReviewError)
                self.assertEqual(str(error),'AI 의미 대조 응답 처리에 실패했습니다.')
                self.assertIsNone(error.__cause__)
                self.assertTrue(error.__suppress_context__)
                displayed=''.join(traceback.format_exception(type(error),error,error.__traceback__))
                self.assertNotIn('UnicodeDecodeError',displayed)
                self.assertNotIn('FAKE-PRIVATE-RESPONSE',displayed)
        self.assertEqual((self.prepared,self.review,self.rows),before)

    def test_memory_result_revalidation_rejects_flags_and_new_request(self):
        result=sr.parse_response(envelope(response_data(self.prepared)),self.prepared)
        for updates in ({'publication_ready':True},{'human_review_required':False},{'status':'verified'}):
            with self.assertRaises(sr.SemanticReviewError):sr.validate_result(dict(result,**updates),self.prepared)
        current=prepare(self.review,self.rows,self.selection,model='gpt-6-luna')
        with self.assertRaises(sr.SemanticReviewError):sr.validate_result(result,current)
