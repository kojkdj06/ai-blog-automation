"""Bounded historical records. Loading these never applies a scope decision."""
import re

HISTORY = 'review_scope_history'
MAX_RECORDS = 200
MAX_SENTENCE = 500
MAX_REASON = 300
OUTCOMES = ('automatic', 'claim', 'uncertain', 'transition', 'commentary')


def validate_scope_history(records):
    if type(records) is not list or len(records) > MAX_RECORDS:
        raise ValueError('문장 분류 기록 목록이 올바르지 않습니다.')
    for record in records:
        if (type(record) is not dict or set(record) != {'revision', 'start', 'sentence', 'outcome', 'reason'}
                or type(record['revision']) is not str or not re.fullmatch('[0-9a-f]{64}', record['revision'])
                or type(record['start']) is not int or record['start'] < 0
                or record['outcome'] not in OUTCOMES
                or type(record['sentence']) is not str or not 0 < len(record['sentence']) <= MAX_SENTENCE
                or type(record['reason']) is not str or len(record['reason']) > MAX_REASON or not record['reason'].strip()):
            raise ValueError('문장 분류 기록의 항목이 올바르지 않습니다.')
