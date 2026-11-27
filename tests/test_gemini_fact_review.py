from copy import deepcopy
from hashlib import sha256
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

from evaluation import gemini_fact_review as gemini
from evaluation.fact_review import prepare_case, read_json, score
from semantic_review import SemanticReviewError, response_schema
from test_semantic_review import MODEL, response_data


class GeminiFactReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cases = read_json(gemini.DATA / 'fact_review_40_approved_v1.json')
        rows = {}
        for row in self.cases:
            baseline = prepare_case(row, MODEL)
            rows[row['id']] = dict(body=json.loads(baseline['body']),
                                   request_revision=baseline['request_revision'],
                                   local_results=baseline['local_results'])
        self.rows = rows
        self.file = self.root / 'prepared.json'
        self.file.write_bytes(gemini.encoded(rows))
        self.plan = gemini.prepare(self.file, gemini.CASES[0])
        self.key = 'fake-secret-not-in-results'
        self.state = self.root / 'state'

    def raw(self, data=None):
        if data is None:
            data = response_data(self.plan['baseline'])
        return gemini.encoded(dict(candidates=[dict(finishReason='STOP', content=dict(
            role='model', parts=[dict(text=json.dumps(data))]))]))

    def send(self, transport, **overrides):
        args = dict(free_tier_confirmed=True, consent=gemini.approval_phrase(self.plan), key=self.key)
        args.update(overrides)
        gemini.send(self.state, self.plan, transport=transport, **args)

    def test_all_five_requests_keep_inputs_exclude_gold_and_verify_hash(self):
        hashes = set()
        for case in gemini.CASES:
            plan = gemini.prepare(self.file, case)
            body = json.loads(plan['body'])
            source = self.rows[case]['body']
            self.assertEqual(body['contents'][0]['parts'][0]['text'],
                             source['input'][0]['content'][0]['text'])
            self.assertEqual(body['systemInstruction']['parts'][0]['text'], source['instructions'])
            self.assertNotIn('gold', json.loads(body['contents'][0]['parts'][0]['text']))
            self.assertNotIn('tools', body)
            hashes.add(plan['request_sha256'])
        self.assertEqual(len(hashes), 5)
        with self.assertRaises(ValueError):
            gemini.prepare(self.file, gemini.CASES[0], 'gemini-pro')
        self.rows[gemini.CASES[0]]['body']['approval'] = True
        self.file.write_bytes(gemini.encoded(self.rows))
        with self.assertRaises(ValueError):
            gemini.prepare(self.file, gemini.CASES[0])

    def test_old_model_and_approval_cannot_be_reused(self):
        self.assertEqual(gemini.MODEL, 'gemini-3.5-flash-lite')
        old_endpoint = gemini.ENDPOINT.replace(gemini.MODEL, 'gemini-2.5-flash')
        old_hash = sha256(gemini.encoded(dict(
            endpoint=old_endpoint, body=json.loads(self.plan['body'])))).hexdigest()
        self.assertNotEqual(old_hash, self.plan['request_sha256'])
        transport = Mock()
        with self.assertRaises(ValueError):
            self.send(transport, consent=f"APPROVE FREE {self.plan['case_id']} {old_hash}")
        with self.assertRaises(ValueError):
            gemini.prepare(self.file, self.plan['case_id'], 'gemini-2.5-flash')
        transport.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_only_wire_schema_drops_array_bounds(self):
        local = json.loads(self.plan['baseline']['body'])['text']['format']['schema']
        wire = json.loads(self.plan['body'])['generationConfig']['responseJsonSchema']
        original = response_schema()
        self.assertEqual(local, original)

        def check_nodes(source, transmitted):
            omitted = {'minLength', 'maxLength', 'minItems', 'maxItems'}
            self.assertEqual(transmitted.keys(), source.keys() - omitted)
            for key, value in transmitted.items():
                if key == 'properties':
                    self.assertEqual(value.keys(), source[key].keys())
                    for name in value:
                        check_nodes(source[key][name], value[name])
                elif key == 'items':
                    check_nodes(source[key], value)
                else:
                    self.assertEqual(value, source[key])

        check_nodes(original, wire)
        self.assertEqual(original['properties']['assessments']['maxItems'], 9)
        self.assertEqual(original['properties']['assessments']['items']['properties']
                         ['citations']['minItems'], 1)

    def test_old_schema_approval_and_existing_attempt_block_send(self):
        old_body = json.loads(self.plan['body'])
        old_schema = old_body['generationConfig']['responseJsonSchema']
        local_schema = response_schema()
        for field in ('assessments', 'source_relations'):
            old_array = old_schema['properties'][field]
            local_array = local_schema['properties'][field]
            for bound in ('minItems', 'maxItems'):
                old_array[bound] = local_array[bound]
                for name, child in old_array['items']['properties'].items():
                    if child['type'] == 'array':
                        child[bound] = local_array['items']['properties'][name][bound]
        old_hash = sha256(gemini.encoded(dict(endpoint=gemini.ENDPOINT, body=old_body))).hexdigest()
        self.assertNotEqual(old_hash, self.plan['request_sha256'])

        transport = Mock()
        case_id = self.plan['case_id']
        with self.assertRaisesRegex(ValueError, 'request approval'):
            self.send(transport, consent=f'APPROVE FREE {case_id} {old_hash}')
        self.assertFalse(self.state.exists())
        self.state.mkdir()
        attempt = self.state / 'synthetic-01.attempt.json'
        previous = gemini.encoded(dict(model=gemini.MODEL, request_sha256=old_hash))
        attempt.write_bytes(previous)
        with self.assertRaises(FileExistsError):
            self.send(transport)
        self.assertEqual(attempt.read_bytes(), previous)
        transport.assert_not_called()

    def test_local_validator_rejects_invalid_arrays_ids_and_offsets(self):
        original = response_data(self.plan['baseline'])
        for kind, expected_error in (
            ('missing_citation', '항목 수'),
            ('too_many_citations', '항목 수'),
            ('wrong_assessment_id', '대상이 잘못됐습니다'),
            ('wrong_source_id', '인용 자료가 요청과 일치하지 않습니다'),
            ('wrong_offset', '인용이 전송한 원문과 일치하지 않습니다'),
        ):
            with self.subTest(kind=kind):
                data = deepcopy(original)
                assessment = data['assessments'][0]
                citation = assessment['citations'][0]
                if kind == 'missing_citation':
                    assessment['citations'] = []
                elif kind == 'too_many_citations':
                    assessment['citations'] *= 5
                elif kind == 'wrong_assessment_id':
                    assessment['candidate_id'] = 'unknown-candidate'
                elif kind == 'wrong_source_id':
                    citation['source_id'] = 'unknown-source'
                else:
                    citation['start'] = -1 + citation['end']
                    citation['end'] += 1
                with self.assertRaisesRegex(SemanticReviewError, expected_error):
                    gemini.normalize(self.raw(data), self.plan)

    def test_missing_approvals_mutation_and_invalid_key_block(self):
        transport = Mock()
        for options in ({'free_tier_confirmed': False}, {'consent': ''}, {'key': 'bad\nkey'}):
            with self.assertRaises(ValueError):
                self.send(transport, **options)
        self.plan['body'] = b'{}'
        with self.assertRaises(ValueError):
            self.send(transport)
        transport.assert_not_called()

    def test_success_reuses_scoring_and_blocks_repeat(self):
        raw = self.raw()
        transport = Mock(return_value=raw)
        self.send(transport)
        stem = self.state / gemini.CASES[0]
        self.assertEqual(stem.with_suffix('.response.bin').read_bytes(), raw)
        self.assertEqual(read_json(stem.with_suffix('.attempt.json'))['model'], gemini.MODEL)
        result = read_json(stem.with_suffix('.result.json'))
        self.assertEqual(score(self.cases, result, MODEL)['correct'], 1)
        with self.assertRaises(FileExistsError):
            self.send(transport)
        transport.assert_called_once_with(self.plan['body'], self.key)
        self.assertTrue(all(self.key.encode() not in f.read_bytes() for f in self.state.iterdir()))

    def test_errors_consume_attempt_and_do_not_leak_key(self):
        for idx, failure in enumerate((HTTPError(gemini.ENDPOINT, 400, self.key, {}, None),
                                       HTTPError(gemini.ENDPOINT, 429, self.key, {}, None),
                                       TimeoutError(self.key)), 1):
            self.state = self.root / str(idx)
            transport = Mock(side_effect=failure)
            with self.assertRaisesRegex(ValueError, 'Do not retry') as exc:
                self.send(transport)
            self.assertNotIn(self.key, str(exc.exception))
            with self.assertRaises(FileExistsError):
                self.send(transport)
            transport.assert_called_once()

    def test_http_diagnostic_is_allowlisted_and_attempt_is_preserved(self):
        body = gemini.encoded({'error': {'status': 'INVALID_ARGUMENT', 'message': self.key,
            'details': [
                {'@type': 'type.googleapis.com/google.rpc.ErrorInfo', 'domain': 'googleapis.com',
                 'reason': 'API_KEY_INVALID', 'metadata': {'private': self.key}},
                {'@type': 'type.googleapis.com/google.rpc.BadRequest',
                 'fieldViolations': [{'description': self.key}]},
            ]}})
        transport = Mock(side_effect=HTTPError(gemini.ENDPOINT, 400, self.key, {}, BytesIO(body)))
        with self.assertRaisesRegex(ValueError, r'HTTP 400 \(INVALID_ARGUMENT\)') as caught:
            self.send(transport)
        stem = self.state / gemini.CASES[0]
        attempt = stem.with_suffix('.attempt.json')
        before = attempt.read_bytes()
        self.assertEqual(read_json(stem.with_suffix('.error.json')), dict(
            http_status=400, error_type='INVALID_ARGUMENT', provider_reason='API_KEY_INVALID',
            bad_request_details=True))
        self.assertNotIn(self.key, str(caught.exception))
        self.assertTrue(all(self.key.encode() not in path.read_bytes() for path in self.state.iterdir()))
        with self.assertRaises(FileExistsError):
            self.send(transport)
        self.assertEqual(attempt.read_bytes(), before)
        transport.assert_called_once()

    def test_unrecognized_http_error_content_is_omitted(self):
        for raw in (b'not JSON', b'x' * 8193,
                    gemini.encoded({'error': {'status': self.key, 'message': self.key}})):
            with self.subTest(raw_size=len(raw)):
                self.assertEqual(gemini.http_diagnostic(
                    HTTPError(gemini.ENDPOINT, 400, self.key, {}, BytesIO(raw))),
                    dict(http_status=400, error_type='http_error'))

    def test_invalid_citation_saves_only_raw_response(self):
        data = response_data(self.plan['baseline'])
        data['assessments'][0]['citations'][0]['start'] += 1
        with self.assertRaisesRegex(ValueError, 'could not be stored or validated'):
            self.send(Mock(return_value=self.raw(data)))
        self.assertTrue((self.state / 'synthetic-01.response.bin').is_file())
        self.assertFalse((self.state / 'synthetic-01.result.json').exists())
