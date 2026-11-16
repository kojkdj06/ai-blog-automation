"""Pure record tests: only virtual inputs and fake AI JSON, no files or network."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import semantic_records as rec
from semantic_review import parse_response
from manual_sources import text_hash
from test_semantic_review import fixture,prepare,response_data,envelope,DRAFT,MODEL

ID='11111111-1111-4111-8111-111111111111'
CREATED='2026-11-16T10:00:00+09:00'


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.review,self.sources,self.selection=fixture()
        self.prepared=prepare(self.review,self.sources,self.selection)
        self.result=parse_response(envelope(response_data(self.prepared)),self.prepared)
        self.args=dict(selections=self.selection,model=MODEL,record_id=ID,created_at=CREATED,
                       origin_work_id='legacy:virtual.json',confirmed_at=CREATED,
                       confirmed_revision=self.prepared['request_revision'])
        self.record=self.create()

    def create(self,**kw):
        args=dict(self.args,**kw)
        return rec.create_record(self.result,self.review,DRAFT,self.sources,**args)

    def rehash(self,r):r['record_sha256']=rec.record_sha256(r);return r

    def test_round_trip_determinism_normalized_hash_and_no_runtime_fields(self):
        restored=json.loads(json.dumps(self.record,ensure_ascii=False,indent=2))
        self.assertEqual(rec.validate_record(restored),self.record)
        self.assertEqual(self.create(),self.record)
        self.assertEqual(rec.record_sha256(dict(reversed(list(restored.items())))),self.record['record_sha256'])
        self.assertNotIn('body',restored)
        for key in ('execution','publication_ready','consent_revision','request_revision','local_path'):
            self.assertNotIn(key,restored)
        for s in restored['claims']:
            for c in s['candidates']:self.assertNotIn('text',c['excerpt'])

    def test_human_confirmation_and_ai_result_must_be_current(self):
        for kw in ({'confirmed_revision':None},{'confirmed_revision':'0'*64},
                   {'confirmed_at':'2026-11-17T00:00:00+09:00'},{'created_at':'invalid'},
                   {'record_id':'../bad'},{'origin_work_id':'../work'}):
            with self.subTest(kw=kw),self.assertRaises(rec.SemanticRecordError):self.create(**kw)
        changed=deepcopy(self.result);changed['publication_ready']=True
        with self.assertRaises(rec.SemanticRecordError):
            rec.create_record(changed,self.review,DRAFT,self.sources,**self.args)

    def test_no_input_mutation_or_aliases(self):
        before=deepcopy((self.review,self.sources,self.selection,self.result,self.record))
        validated=rec.validate_record(self.record)
        validated['claims'][0]['text']='changed'
        rec.append_record(None,self.record)
        self.assertEqual((self.review,self.sources,self.selection,self.result,self.record),before)

    def test_unknown_fields_wrong_types_versions_and_hash_rejected(self):
        for update in ({'version':2},{'version':True},{'consent':True},{'record_sha256':'0'*64},
                       {'ai_result':[]},{'claims':{}},{'input_binding':[]},{'draft_title':5},
                       {'created_at':CREATED[:-6]},{'semantic_algorithm':'future'}):
            r=deepcopy(self.record);r.update(update)
            with self.subTest(update=update),self.assertRaises(rec.SemanticRecordError):rec.validate_record(r)

    def test_text_tampering_fails_checksum(self):
        r=deepcopy(self.record);r['claims'][0]['candidates'][0]['context']['text']='변조'
        with self.assertRaises(rec.SemanticRecordError):rec.validate_record(r)

    def test_rehashed_invalid_positions_quotes_and_ids_still_rejected(self):
        for change in ('quote','offset','candidate','context','pair','verdict'):
            r=deepcopy(self.record)
            if change=='quote':r['ai_result']['assessments'][0]['citations'][0]['text']='변조'
            if change=='offset':r['ai_result']['assessments'][0]['citations'][0]['start']=True
            if change=='candidate':r['claims'][0]['candidates'][0]['candidate_id']='0'*64
            if change=='context':r['claims'][0]['candidates'][0]['context']['start']=1
            if change=='pair':r['source_pairs']=[]
            if change=='verdict':r['ai_result']['assessments'][0]['outcome']='verified'
            self.rehash(r)
            with self.subTest(change=change),self.assertRaises(rec.SemanticRecordError):rec.validate_record(r)

    def test_duplicate_record_ids_and_maximum_count_no_deletion(self):
        bundle=rec.append_record(None,self.record);before=deepcopy(bundle)
        with self.assertRaises(rec.SemanticRecordError):rec.append_record(bundle,self.record)
        self.assertEqual(bundle,before)
        for i in (2,3):bundle=rec.append_record(bundle,self.create(record_id=f'{i:08d}-1111-4111-8111-111111111111'))
        self.assertEqual(len(bundle['records']),3);before=deepcopy(bundle)
        with self.assertRaises(rec.SemanticRecordLimitError):rec.append_record(bundle,self.create(record_id='44444444-1111-4111-8111-111111111111'))
        self.assertEqual(bundle,before)

    def test_individual_bundle_and_complexity_limits(self):
        r=deepcopy(self.record);r['padding']='가'*(128*1024)
        with self.assertRaises(rec.SemanticRecordLimitError):rec.validate_record(r)
        with patch.object(rec,'MAX_RECORD_BYTES',len(rec._encode(self.record,128*1024))-1):
            with self.assertRaises(rec.SemanticRecordLimitError):rec.validate_record(self.record)
        bundle={'version':1,'records':[self.record]}
        with patch.object(rec,'MAX_BUNDLE_BYTES',len(rec._encode(bundle,384*1024))-1):
            with self.assertRaises(rec.SemanticRecordLimitError):rec.validate_records(bundle)
        deep=[];node=deep
        for _ in range(25):node.append([]);node=node[0]
        with self.assertRaises(rec.SemanticRecordLimitError):rec.validate_records({'version':1,'records':deep})

    def test_currentness_does_not_grant_approval(self):
        result=rec.evaluate_currentness(self.record,DRAFT,self.sources)
        self.assertTrue(result['input_match']);self.assertEqual(result['status'],'historical')
        self.assertFalse(result['publication_ready']);self.assertTrue(result['human_review_required'])
        changed=deepcopy(self.sources);changed[0]['text']+='새 내용';changed[0]['sha256']=text_hash(changed[0]['text'])
        for draft,sources,title in ((DRAFT+'변경',self.sources,''),(DRAFT,changed,''),(DRAFT,self.sources,'다른 제목')):
            r=rec.evaluate_currentness(self.record,draft,sources,title)
            self.assertFalse(r['input_match']);self.assertEqual(r['reference_status'],'historical_unconfirmed')

    def test_legacy_absence_and_unsupported_bundle_version(self):
        self.assertEqual(rec.validate_records(),{'version':1,'records':[]})
        self.assertEqual(rec.validate_records(None),{'version':1,'records':[]})
        with self.assertRaises(rec.SemanticRecordError):rec.validate_records({'version':2,'records':[]})

    def test_pure_module_no_environment_or_clock_or_network(self):
        with patch('uuid.uuid4',side_effect=AssertionError('no UUID generation')),patch.dict('os.environ',{},clear=True):
            self.assertEqual(self.create(),self.record)

    def test_valid_history_missing_current_candidate_is_unconfirmed_not_corruption(self):
        current=deepcopy(self.review);current['sentences'][0]['candidates']=[]
        with patch.object(rec,'review_claims',return_value=current):
            r=rec.evaluate_currentness(self.record,DRAFT,self.sources)
        self.assertEqual(r['reference_status'],'historical_unconfirmed')
        self.assertFalse(r['publication_ready'])
        damaged=deepcopy(self.record);damaged['record_sha256']='0'*64
        with self.assertRaises(rec.SemanticRecordError):rec.evaluate_currentness(damaged,DRAFT,self.sources)

    def test_unsupported_historical_versions_are_distinct(self):
        for field,value in [('version',2),('prompt_sha256','0'*64),('schema_sha256','0'*64)]:
            r=deepcopy(self.record);r[field]=value;self.rehash(r)
            with self.assertRaises(rec.UnsupportedSemanticRecordError):rec.validate_record(r)
        with patch.object(rec,'INSTRUCTIONS','future prompt'):
            with self.assertRaises(rec.UnsupportedSemanticRecordError):rec.validate_record(self.record)
        with patch.object(rec,'response_schema',return_value={'future':True}):
            with self.assertRaises(rec.UnsupportedSemanticRecordError):rec.validate_record(self.record)

    def test_invalid_public_inputs_are_fixed_errors_without_internal_details(self):
        calls=[lambda:rec.evaluate_currentness(self.record,None,self.sources),
               lambda:rec.evaluate_currentness(self.record,DRAFT,{}),
               lambda:rec.validate_records([]),lambda:rec.append_record(None,[]),
               lambda:rec.record_sha256({'x':object()}),lambda:self.create(created_at='999999-99-99'),
               lambda:self.create(confirmed_at=[])]
        for call in calls:
            with self.assertRaises(rec.SemanticRecordError) as error:call()
            self.assertNotIn(DRAFT,str(error.exception))
            self.assertNotIsInstance(error.exception,(TypeError,AttributeError,KeyError))

    def test_rehashed_wrong_types_and_citations_still_error_not_unconfirmed(self):
        for change in ('claims','quote','date','extra'):
            r=deepcopy(self.record)
            if change=='claims':r['claims'][0]['candidates']=False
            if change=='quote':r['ai_result']['assessments'][0]['citations'][0]['end']=True
            if change=='date':r['created_at']='2026-02-30T00:00:00+09:00'
            if change=='extra':r['consent']=True
            self.rehash(r)
            with self.assertRaises(rec.SemanticRecordError):rec.evaluate_currentness(r,DRAFT,self.sources)

    def test_huge_and_non_json_inputs_preserve_error_family(self):
        for value in ({'x':'가'*(128*1024+1)}, {'x':float('nan')}, {'x':b'private'}, {'x':'\ud800'}):
            with self.assertRaises(rec.SemanticRecordError):rec.record_sha256(value)
