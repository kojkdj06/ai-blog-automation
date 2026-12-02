"""Local OpenAI Responses approvals and conservative USD accounting."""
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid


class BudgetError(ValueError):
    pass


# Official model pages checked 2026-11-23. Rates in micro-USD per million tokens.
# Luna uses its highest Standard context rates, including cache writes and a
# regional allowance. GPT-4.1 mini is deprecated and account access can vary.
PRICES = {
    'gpt-4.1-mini': (1_047_576, 400_000, 1_600_000),
    'gpt-6-luna': (1_050_000, 275_000, 825_000),
}
OUTPUT_LIMITS = {'generation': 2000, 'review': 4000}
APP_ID = 0x4F414932
MISSING = 'OpenAI 비용 원장이 초기화되지 않았거나 안전하게 열 수 없습니다.'
CHANGED = 'OpenAI 작업 승인 또는 요청이 변경되었습니다. 현재 내용을 확인하고 새로 승인하세요.'
SPENT = '이 작업 승인에서 해당 호출을 이미 시도했습니다. 자동 재전송하지 않습니다.'
UNPRICED = '이 모델의 비용을 확인할 수 없어 OpenAI 전송을 차단했습니다.'
DB_FAILURE = 'OpenAI 비용 원장 처리 결과를 확인할 수 없습니다. 사용량을 확인하세요. 자동 재시도하지 않습니다.'
BASE_KEYS = {'model', 'instructions', 'input', 'max_output_tokens', 'store', 'service_tier'}
SCHEMA = (
    '''CREATE TABLE grants (
        id TEXT PRIMARY KEY, work TEXT NOT NULL, scope TEXT NOT NULL,
        draft TEXT NOT NULL, kind TEXT NOT NULL, first_request TEXT NOT NULL,
        created TEXT NOT NULL, call_cap INTEGER NOT NULL, work_cap INTEGER NOT NULL,
        month_cap INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)))''',
    '''CREATE TABLE active (
        work TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(id))''',
    '''CREATE TABLE attempts (
        id TEXT PRIMARY KEY, grant_id TEXT NOT NULL REFERENCES grants(id),
        kind TEXT NOT NULL CHECK(kind IN ('generation','review')),
        request_hash TEXT NOT NULL, started TEXT NOT NULL, period TEXT NOT NULL,
        held INTEGER NOT NULL CHECK(held > 0),
        settled INTEGER CHECK(settled >= 0 AND settled <= held),
        UNIQUE(grant_id,kind))''',
    '''CREATE INDEX attempt_period ON attempts(period)''',
)


def sha(value):
    return hashlib.sha256(value).hexdigest()


def digest(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), allow_nan=False).encode('utf-8'))


def usd(value):
    return f'${value // 1_000_000}.{value % 1_000_000:06d}'


@dataclass(frozen=True)
class Quote:
    model: str
    input_cap: int
    output_cap: int
    input_rate: int
    output_rate: int

    def cost(self, input_tokens, output_tokens):
        return (input_tokens * self.input_rate + output_tokens * self.output_rate + 999_999) // 1_000_000

    @property
    def maximum(self):
        return self.cost(self.input_cap, self.output_cap)

    def caption(self):
        return f'{self.model} · 입력 최대 {self.input_cap:,} / 출력 최대 {self.output_cap:,}토큰 · 비용 상한 {usd(self.maximum)}'


def model_quote(model, kind):
    if model not in PRICES:
        raise BudgetError(UNPRICED)
    input_cap, input_rate, output_rate = PRICES[model]
    return Quote(model, input_cap, OUTPUT_LIMITS[kind], input_rate, output_rate)


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def quote_request(kind, body):
    try:
        wire = json.loads(body, object_pairs_hook=_unique_object)
        permitted = BASE_KEYS | ({'text'} if kind == 'review' else set())
        if (
            set(wire) != permitted or wire['store'] is not False or wire['service_tier'] != 'default'
            or not isinstance(wire['instructions'], str) or len(wire['input']) != 1
            or set(wire['input'][0]) != {'role', 'content'} or wire['input'][0]['role'] != 'user'
            or len(wire['input'][0]['content']) != 1
        ):
            raise ValueError
        part = wire['input'][0]['content'][0]
        if (set(part) != {'type', 'text'} or part['type'] != 'input_text' or not isinstance(part['text'], str)
                or type(wire['max_output_tokens']) is not int or wire['max_output_tokens'] != OUTPUT_LIMITS[kind]):
            raise ValueError
        if kind == 'review' and (set(wire['text']) != {'format'}
                or wire['text']['format']['type'] != 'json_schema'):
            raise ValueError
        return model_quote(wire['model'], kind)
    except BudgetError:
        raise
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        raise BudgetError('비용을 산정할 수 없는 OpenAI 요청 형식입니다.') from None


def ledger_path():
    if os.name == 'nt':
        value = os.environ.get('LOCALAPPDATA')
        if not value or not Path(value).is_absolute():
            raise BudgetError(MISSING)
        root = Path(value)
    else:
        root = Path.home() / '.local' / 'state'
    return root / 'AI Blog Automation' / 'openai-budget-v29.sqlite3'


def configured_limits():
    try:
        limits = tuple(int(os.environ['OPENAI_BUDGET_' + key + '_MICROUSD'])
                       for key in ('CALL', 'WORK', 'MONTH'))
    except (KeyError, ValueError):
        limits = ()
    if not limits or not 0 < limits[0] <= limits[1] <= limits[2] <= 10**12:
        raise BudgetError('OpenAI 호출별·작업별·월간 비용 한도(USD 백만분의 1)를 설정하세요.')
    return limits


def _connection(path):
    conn = sqlite3.connect(path.absolute().as_uri() + '?mode=rw', uri=True, timeout=2, isolation_level=None)
    try:
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA synchronous=EXTRA')
        # Extra sync matters with a DELETE journal. Fail closed if the file was reconfigured.
        if conn.execute('PRAGMA journal_mode').fetchone()[0] != 'delete':
            raise BudgetError(MISSING)
        return conn
    except BaseException:
        conn.close()
        raise


@contextmanager
def transaction(path, *, initialize=False):
    try:
        with closing(_connection(path)) as conn:
            conn.execute('BEGIN IMMEDIATE')
            if not initialize:
                if (conn.execute('PRAGMA application_id').fetchone()[0] != APP_ID
                        or conn.execute('PRAGMA user_version').fetchone()[0] != 1):
                    raise BudgetError(MISSING)
                schema = {r[0] for r in conn.execute(
                    'SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL')}
                if schema != set(SCHEMA):
                    raise BudgetError(MISSING)
            try:
                yield conn
                conn.commit()
            finally:
                if conn.in_transaction:
                    conn.rollback()
    except (OSError, sqlite3.Error, OverflowError):
        raise BudgetError(DB_FAILURE) from None


def initialize(path):
    """Provision once before operation; never replace an existing file."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb'):
            pass
    except OSError:
        raise BudgetError('OpenAI 원장 파일이 이미 있거나 만들 수 없습니다.') from None
    with transaction(path, initialize=True) as conn:
        for statement in SCHEMA:
            conn.execute(statement)
        conn.execute(f'PRAGMA application_id={APP_ID}')
        conn.execute('PRAGMA user_version=1')


@dataclass(frozen=True)
class Approval:
    id: str
    work: str
    scope: str
    draft: str
    limits: tuple[int, int, int]


@dataclass(frozen=True)
class Permit:
    approval: Approval
    request_hash: str


def _latest(conn, work):
    row = conn.execute('SELECT grant_id FROM active WHERE work=?', (work,)).fetchone()
    return row[0] if row else None


def latest(path, work):
    with transaction(path) as conn:
        return _latest(conn, work)


def _active(conn, approval):
    row = conn.execute('''SELECT g.scope,g.draft,g.kind,g.first_request,g.call_cap,g.work_cap,g.month_cap FROM active a
                          JOIN grants g ON a.grant_id=g.id AND a.work=g.work
                          WHERE a.work=? AND a.grant_id=? AND g.revoked=0''', (approval.work, approval.id)).fetchone()
    if row is None or row[:2] != (approval.scope, approval.draft) or row[4:] != approval.limits:
        raise BudgetError(CHANGED)
    return row


def available(path, approval, kind, request_hash):
    with transaction(path) as conn:
        _, _, first_kind, first_request, *_ = _active(conn, approval)
        if first_kind == kind and first_request != request_hash:
            return False
        return conn.execute('SELECT 1 FROM attempts WHERE grant_id=? AND kind=?',
                            (approval.id, kind)).fetchone() is None


def authorize(path, approval, prior, kind, request_hash, now=None):
    """Explicit approval. A displayed prior ID protects against stale tabs replacing an approval."""
    now = now or datetime.now(timezone.utc)
    with transaction(path) as conn:
        current = _latest(conn, approval.work)
        if current == approval.id:
            if _active(conn, approval)[2:4] != (kind, request_hash):
                raise BudgetError(CHANGED)
            return
        if current != prior or conn.execute('SELECT 1 FROM grants WHERE id=?',
                                            (approval.id,)).fetchone():
            raise BudgetError(CHANGED)
        conn.execute('''INSERT INTO grants(id,work,scope,draft,kind,first_request,created,call_cap,work_cap,month_cap)
                        VALUES (?,?,?,?,?,?,?,?,?,?)''',
                     (approval.id, approval.work, approval.scope, approval.draft, kind, request_hash,
                      now.isoformat(), *approval.limits))
        conn.execute('INSERT INTO active VALUES (?,?) ON CONFLICT(work) DO UPDATE SET grant_id=excluded.grant_id',
                     (approval.work, approval.id))


def revoke(path, approval):
    with transaction(path) as conn:
        conn.execute('UPDATE grants SET revoked=1 WHERE id=? AND work=?',
                     (approval.id, approval.work))


def reserve(path, permit, kind, body, limits, now=None):
    if not isinstance(permit, Permit):
        raise BudgetError(CHANGED)
    if permit.request_hash != sha(body):
        raise BudgetError(CHANGED)
    quote = quote_request(kind, body)
    now = now or datetime.now(timezone.utc)
    period = now.strftime('%Y-%m')
    attempt = str(uuid.uuid4())
    approval = permit.approval
    maximum = quote.maximum
    with transaction(path) as conn:
        _, _, first_kind, first_request, *_ = _active(conn, approval)
        if first_kind == kind and first_request != permit.request_hash:
            raise BudgetError(CHANGED)
        if conn.execute('SELECT 1 FROM attempts WHERE grant_id=? AND kind=?',
                        (approval.id, kind)).fetchone():
            raise BudgetError(SPENT)
        per_call, per_work, per_month = map(min, limits, approval.limits)
        work = conn.execute('''SELECT COALESCE(SUM(COALESCE(a.settled,a.held)),0)
            FROM attempts a JOIN grants g ON g.id=a.grant_id WHERE g.work=?''', (approval.work,)).fetchone()[0]
        month = conn.execute('''SELECT COALESCE(SUM(COALESCE(settled,held)),0)
            FROM attempts WHERE period=? OR settled IS NULL''', (period,)).fetchone()[0]
        if maximum > per_call or work + maximum > per_work or month + maximum > per_month:
            raise BudgetError('OpenAI 호출별·작업별·월간 비용 한도 내에서 이 요청을 예약할 수 없습니다.')
        conn.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,NULL)',
                     (attempt, approval.id, kind, permit.request_hash, now.isoformat(), period, maximum))
    return attempt, quote


def adopt_draft(path, approval, new_draft):
    """Advance only the current grant after its allowed generation produced a locally accepted draft."""
    with transaction(path) as conn:
        _active(conn, approval)
        if conn.execute('SELECT 1 FROM attempts WHERE grant_id=? AND kind=?',
                        (approval.id, 'generation')).fetchone() is None:
            raise BudgetError(CHANGED)
        conn.execute('UPDATE grants SET draft=? WHERE id=?', (new_draft, approval.id))


def _settle(path, attempt, cost):
    with transaction(path) as conn:
        changed = conn.execute('''UPDATE attempts SET settled=? WHERE id=? AND settled IS NULL AND held>=?''',
                               (cost, attempt, cost)).rowcount
        if changed != 1:
            raise BudgetError(DB_FAILURE)


def _response_cost(raw, quote):
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
        usage = data['usage']
        inputs, outputs = usage['input_tokens'], usage['output_tokens']
        # The provider can return a snapshot name for a documented alias.
        model = data['model']
        known_model = model == quote.model or (
            quote.model == 'gpt-4.1-mini' and model == 'gpt-4.1-mini-2025-04-14')
        if (not known_model or data['service_tier'] != 'default'
                or type(inputs) is not int or type(outputs) is not int or not 0 < inputs <= quote.input_cap
                or not 0 <= outputs <= quote.output_cap or type(usage['total_tokens']) is not int
                or usage['total_tokens'] != inputs + outputs):
            return None
        return quote.cost(inputs, outputs)
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


def metered_post(kind, body, key, transport, permit, *, dispatch_guard=None):
    if not isinstance(permit, Permit):
        raise BudgetError(CHANGED)
    path = ledger_path()
    with (dispatch_guard() if dispatch_guard else nullcontext(True)) as allowed:
        if allowed:
            attempt, quote = reserve(path, permit, kind, body, configured_limits())
        else:
            revoke(path, permit.approval)
    if not allowed:
        raise BudgetError('계획이 중단되어 호출을 시작하지 않았습니다. 새 승인이 필요합니다.')
    # Reservation is fully committed and the connection closed before I/O.
    raw = transport(body, key)
    cost = _response_cost(raw, quote)
    if cost is not None:
        _settle(path, attempt, cost)
    return raw


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='Create a dedicated OpenAI budget ledger for a first installation.')
    parser.add_argument('--initialize-new', required=True, action='store_true',
                        help='Create a new file only. Never use to replace a missing prior ledger.')
    parser.parse_args()
    try:
        initialize(ledger_path())
    except BudgetError as error:
        parser.exit(1, str(error) + '\n')
    print('OpenAI 비용 원장을 새로 초기화했습니다.')
