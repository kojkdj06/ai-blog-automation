"""SQLite monthly budget and single-use Tavily authorization."""
import argparse
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4


class BudgetError(ValueError):
    pass


class ApprovalError(BudgetError):
    pass


BUDGET_SQL = ('CREATE TABLE budget(period TEXT PRIMARY KEY,total INTEGER,used INTEGER,'
              'reserved INTEGER,calls INTEGER,halted INTEGER)')
ATTEMPTS_SQL = """CREATE TABLE tavily_attempts_v1(
    approval_id TEXT PRIMARY KEY NOT NULL,
    period TEXT NOT NULL,
    binding TEXT NOT NULL,
    attempt_id TEXT UNIQUE,
    expected INTEGER,
    actual INTEGER,
    CHECK (
        (attempt_id IS NULL AND expected IS NULL AND actual IS NULL) OR
        (attempt_id IS NOT NULL AND expected IS NOT NULL AND expected > 0
         AND (actual IS NULL OR actual >= 0))
    )
)"""


class CreditLedger:
    def __init__(self, path, period):
        self.path = Path(path)
        self.period = period

    def connect(self):
        # Read/write existing file only, even if it disappears during connection.
        if not self.path.is_file():
            raise BudgetError('무료 사용량 원장이 없습니다. 사용 기간·기존 사용량·예약량을 먼저 확인해야 합니다.')
        return sqlite3.connect(self.path.absolute().as_uri() + '?mode=rw', uri=True, timeout=5)

    @contextmanager
    def transaction(self):
        try:
            with closing(self.connect()) as db, db:
                db.execute('PRAGMA synchronous=FULL')
                yield db
        except sqlite3.Error:
            raise BudgetError('크레딧 원장을 읽거나 기록할 수 없습니다. 원장을 확인하세요.') from None

    @classmethod
    def initialize(cls, path, period, free_total, used=0, reserved=0):
        if any(type(v) is not int or v < 0 for v in (free_total, used, reserved)) or free_total == 0:
            raise BudgetError('무료 총량·사용량·예약량은 올바른 정수여야 합니다.')
        path = Path(path)
        with path.open('xb'):
            pass
        ledger = cls(path, period)
        with ledger.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute(BUDGET_SQL)
            db.execute('INSERT INTO budget VALUES(?,?,?,?,0,0)', (period, free_total, used, reserved))
            db.execute(ATTEMPTS_SQL)
        return ledger

    def _budget(self, db):
        row = db.execute('SELECT total,used,reserved,calls,halted FROM budget WHERE period=?',
                         (self.period,)).fetchone()
        if row is None:
            raise BudgetError('사용 기간이 원장과 다릅니다. 자동 초기화하지 않습니다.')
        if (any(type(v) is not int or v < 0 for v in row) or row[0] == 0 or row[4] not in (0, 1)):
            raise BudgetError('원장 사용량 또는 차단 상태가 올바르지 않습니다.')
        return row

    def _attempts_present(self, db):
        row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='tavily_attempts_v1'").fetchone()
        if row is None:
            return False
        if row[0] != ATTEMPTS_SQL:
            raise BudgetError('Tavily 시도 기록 형식이 올바르지 않습니다.')
        return True

    def migrate(self):
        """Add attempt tracking without interpreting any legacy aggregate reservation."""
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            self._budget(db)
            if not self._attempts_present(db):
                db.execute(ATTEMPTS_SQL)
                self._attempts_present(db)

    def issue(self, approval_id, binding):
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            self._budget(db)
            self._require_attempts(db)
            if db.execute('SELECT 1 FROM tavily_attempts_v1 WHERE approval_id=?', (approval_id,)).fetchone():
                raise ApprovalError('이미 발급된 승인입니다. 화면에서 승인 상태를 확인하세요.')
            db.execute('INSERT INTO tavily_attempts_v1(approval_id,period,binding) VALUES(?,?,?)',
                       (approval_id, self.period, binding))

    def cancel_approval(self, approval_id, binding):
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            self._require_attempts(db)
            # Keep the issued ID occupied without creating a billable attempt.
            db.execute("UPDATE tavily_attempts_v1 SET binding='' "
                       "WHERE approval_id=? AND binding=? AND period=? AND attempt_id IS NULL",
                       (approval_id, binding, self.period))

    def _require_attempts(self, db):
        if not self._attempts_present(db):
            raise BudgetError('v2.7 승인 기록이 없습니다. 기존 원장 백업 및 마이그레이션이 필요합니다.')

    def reserve(self, expected, *, approval_id, binding):
        if type(expected) is not int or expected < 1:
            raise BudgetError('예상 사용량이 올바르지 않습니다.')
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            self._require_attempts(db)
            total, used, reserved, _, halted = self._budget(db)
            row = db.execute('SELECT binding,attempt_id FROM tavily_attempts_v1 WHERE approval_id=? AND period=?',
                             (approval_id, self.period)).fetchone()
            if row is None or row[0] != binding:
                raise ApprovalError('현재 검색어·요청 조건·작업에 대한 새 승인이 필요합니다.')
            if row[1] is not None:
                raise ApprovalError('중복 차단: 이미 사용한 승인입니다. 다시 검색하려면 새 승인이 필요합니다.')
            if halted:
                raise BudgetError('예상 초과 과금이 기록되어 호출을 차단했습니다.')
            if used + reserved + expected > total * 80 // 100:
                raise BudgetError('무료 크레딧 20% 보호 한도: 사용량 + 예약량 + 예상 사용량이 허용량을 초과합니다.')
            attempt_id = str(uuid4())
            db.execute('UPDATE tavily_attempts_v1 SET attempt_id=?,expected=? WHERE approval_id=?',
                       (attempt_id, expected, approval_id))
            db.execute('UPDATE budget SET reserved=reserved+?,calls=calls+1 WHERE period=?',
                       (expected, self.period))
        return attempt_id

    def settle(self, attempt_id, actual, *, approval_id):
        if type(actual) is not int or actual < 0:
            raise BudgetError('실제 사용량이 올바르지 않습니다.')
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            self._require_attempts(db)
            _, _, reserved, _, _ = self._budget(db)
            row = db.execute('SELECT expected,actual FROM tavily_attempts_v1 '
                             'WHERE attempt_id=? AND period=? AND approval_id=?',
                             (attempt_id, self.period, approval_id)).fetchone()
            if row is None or row[1] is not None:
                raise BudgetError('정산할 미확정 시도 기록이 없거나 이미 정산됐습니다.')
            expected = row[0]
            outstanding = db.execute('SELECT COALESCE(SUM(expected),0) FROM tavily_attempts_v1 '
                                     'WHERE period=? AND attempt_id IS NOT NULL AND actual IS NULL',
                                     (self.period,)).fetchone()[0]
            if reserved < outstanding:
                raise BudgetError('원장 예약 합계가 미확정 시도와 일치하지 않습니다.')
            db.execute('UPDATE tavily_attempts_v1 SET actual=? WHERE attempt_id=?', (actual, attempt_id))
            db.execute('UPDATE budget SET reserved=reserved-?,used=used+?,halted=MAX(halted,?) WHERE period=?',
                       (expected, max(expected, actual), int(actual > expected), self.period))

    def stats(self):
        with self.transaction() as db:
            return dict(zip(('free_total', 'used_credits', 'reserved_credits', 'call_attempts'),
                            self._budget(db)[:4]))


def main():
    parser = argparse.ArgumentParser(description='기존 Tavily 원장에 v2.7 승인 기록 테이블을 추가합니다.')
    parser.add_argument('--migrate', required=True, type=Path)
    parser.add_argument('--period', required=True)
    args = parser.parse_args()
    try:
        CreditLedger(args.migrate, args.period).migrate()
    except BudgetError as exc:
        parser.exit(1, str(exc) + '\n')
    print('v2.7 원장 스키마 확인 완료. 기존 집계는 보존했습니다.')


if __name__ == '__main__':
    main()
