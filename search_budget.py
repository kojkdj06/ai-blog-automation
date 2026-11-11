"""소규모 로컬 예산 원장. 20% 보호, 사용 중 예약은 트랜잭션으로 확보."""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


class BudgetError(ValueError):
    pass


class CreditLedger:
    def __init__(self, path, period):
        self.path = Path(path)
        self.period = period

    def connect(self):
        if not self.path.is_file():
            raise BudgetError('무료 사용량 원장이 없습니다. 사용 기간·기존 사용량·예약량을 먼저 확인해야 합니다.')
        return sqlite3.connect(self.path, timeout=5)

    @contextmanager
    def transaction(self):
        try:
            with closing(self.connect()) as db, db:
                yield db
        except sqlite3.Error:
            raise BudgetError('크레딧 원장을 읽거나 기록할 수 없어 호출을 차단했습니다. 원장을 확인하세요.') from None

    @classmethod
    def initialize(cls, path, period, free_total, used=0, reserved=0):
        if any(type(v) is not int or v < 0 for v in (free_total, used, reserved)) or free_total == 0:
            raise BudgetError('무료 총량·사용량·예약량은 올바른 정수여야 합니다.')
        path=Path(path)
        # 기존 원장을 초기화하여 예산 제한을 우회하지 않습니다.
        with path.open('xb'):
            pass
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE budget(period TEXT PRIMARY KEY,total INTEGER,used INTEGER,reserved INTEGER,calls INTEGER,halted INTEGER)')
            db.execute('INSERT INTO budget VALUES(?,?,?,?,0,0)',(period,free_total,used,reserved))
        return cls(path,period)

    def reserve(self, expected=1):
        if type(expected) is not int or expected < 1:
            raise BudgetError('예상 사용량이 올바르지 않습니다.')
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT total,used,reserved,halted FROM budget WHERE period=?',(self.period,)).fetchone()
            if row is None:
                raise BudgetError('사용 기간이 원장과 다릅니다. 자동 초기화하지 않습니다.')
            total,used,reserved,halted=row
            if halted or any(type(v) is not int or v < 0 for v in (total,used,reserved)):
                raise BudgetError('원장 사용량이 비정상이거나 예상 초과 과금이 기록되어 호출을 차단했습니다.')
            if used+reserved+expected > total*80//100:
                raise BudgetError('무료 크레딧 20% 보호 한도: 사용량 + 예약량 + 예상 사용량이 허용량을 초과합니다.')
            db.execute('UPDATE budget SET reserved=reserved+?,calls=calls+1 WHERE period=?',(expected,self.period))

    def settle(self, expected, actual):
        # 명확한 성공만 정산. 불명확한 실패는 예약을 남겨 재사용하지 않습니다.
        with self.transaction() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE budget SET reserved=reserved-?,used=used+? WHERE period=? AND reserved>=?',
                       (expected,max(expected,actual),self.period,expected))
            if actual > expected:
                db.execute('UPDATE budget SET halted=1 WHERE period=?',(self.period,))

    def stats(self):
        with self.transaction() as db:
            row=db.execute('SELECT total,used,reserved,calls FROM budget WHERE period=?',(self.period,)).fetchone()
        if row is None:
            raise BudgetError('사용 기간을 확인하세요.')
        return dict(zip(('free_total','used_credits','reserved_credits','call_attempts'),row))
