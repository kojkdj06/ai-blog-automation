"""테스트 전용 가짜 claude 프로그램(외부 접속 없음). 진짜 Claude Code CLI 대신 실행된다.

같은 폴더의 mode.txt로 동작을 고른다. 받은 인자·환경변수·표준 입력은 calls.jsonl에 남긴다.
  ok            로그인=구독, 대조 결과는 보낸 구절을 그대로 인용(형식 정상)
  api_key       로그인 방식이 API 키
  logged_out    로그인 안 됨
  error         실행은 했지만 오류 결과(is_error)
  bad_citation  인용 위치를 한 글자 틀림
  contradict    첫 후보를 '모순 의심'으로 답함
  sleep         오래 걸림(시간 초과 시험)
"""
import json
import os
import sys
import time

here = os.path.dirname(os.path.abspath(__file__))
mode = open(os.path.join(here, 'mode.txt'), encoding='utf-8').read().strip()
args = sys.argv[1:]
stdin = '' if args[:1] == ['auth'] else sys.stdin.buffer.read().decode('utf-8')
with open(os.path.join(here, 'calls.jsonl'), 'a', encoding='utf-8') as log:
    log.write(json.dumps(dict(args=args, env=dict(os.environ), cwd=os.getcwd(), stdin=stdin), ensure_ascii=False) + '\n')

if args[:2] == ['auth', 'status']:
    method = {'api_key': 'api_key', 'logged_out': 'none'}.get(mode, 'claude.ai')
    print(json.dumps(dict(loggedIn=mode != 'logged_out', authMethod=method, apiProvider='firstParty')))
    sys.exit(0 if mode != 'logged_out' else 1)

if mode == 'sleep':
    time.sleep(30)
if mode == 'error':
    print(json.dumps(dict(type='result', subtype='success', is_error=True, result='rate limited')))
    sys.exit(1)

data = json.loads(stdin)
assessments, relations = [], []
for claim in data['claims']:
    for index, c in enumerate(claim['candidates']):
        start, end, text = c['excerpt']['start'], c['excerpt']['end'], c['excerpt']['text']
        if mode == 'bad_citation':
            end -= 1
        outcome = 'contradicts_in_context' if mode == 'contradict' and index == 0 else 'supports_in_context'
        assessments.append(dict(sentence_id=claim['sentence_id'], candidate_id=c['candidate_id'], outcome=outcome,
                                missing_dimensions=[], reason='가짜 CLI 의견',
                                citations=[dict(candidate_id=c['candidate_id'], source_id=c['source_id'],
                                                start=start, end=end, text=text)]))
by = {(c['candidate_id']): c for claim in data['claims'] for c in claim['candidates']}
for pair in data['source_pairs']:
    cites = []
    for cid in (pair['left_candidate_id'], pair['right_candidate_id']):
        c = by[cid]
        cites.append(dict(candidate_id=cid, source_id=c['source_id'], start=c['excerpt']['start'],
                          end=c['excerpt']['end'], text=c['excerpt']['text']))
    relations.append(dict(pair, business_relation='undetermined', scope_relation='undetermined',
                          content_relation='undetermined', citations=cites, reason='판단 불가'))
out = dict(version=1, input_revision=data['input_revision'], assessments=assessments, source_relations=relations)
print(json.dumps(dict(type='result', subtype='success', is_error=False, result='', structured_output=out,
                      total_cost_usd=0.01), ensure_ascii=False))
