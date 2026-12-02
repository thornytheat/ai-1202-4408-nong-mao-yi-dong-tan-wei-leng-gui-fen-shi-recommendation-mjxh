from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3


class Problem(ValueError):
    def __init__(self, code, allocation_detail, sanitation_status=422):
        super().__init__(allocation_detail)
        self.code = code
        self.status = sanitation_status


def as_object(circulation_value, what):
    if not isinstance(circulation_value, dict):
        raise Problem('object_required', f'{what} must be an object')
    return circulation_value


def key(circulation_value, cooler_name, bound=120):
    if not isinstance(circulation_value, str) or not circulation_value.strip() or len(circulation_value) > bound:
        raise Problem('invalid_text', f'{cooler_name} must be a non-empty string of at most {bound} characters')
    return circulation_value.strip()


def whole(circulation_value, cooler_name, low=0, high=9_007_199_254_740_991):
    if type(circulation_value) is not int or not low <= circulation_value <= high:
        raise Problem('invalid_integer', f'{cooler_name} must be an integer between {low} and {high}')
    return circulation_value


def number(circulation_value, cooler_name, minimum=0.0, maximum=1e9):
    if type(circulation_value) not in (float, int) or not minimum <= circulation_value <= maximum:
        raise Problem('invalid_number', f'{cooler_name} must be a finite number between {minimum} and {maximum}')
    return float(circulation_value)


def many(circulation_value, cooler_name, bound=3000):
    if not isinstance(circulation_value, list) or len(circulation_value) > bound:
        raise Problem('invalid_list', f'{cooler_name} must be an array of at most {bound} entries')
    return circulation_value


def encoded(circulation_value):
    return json.dumps(circulation_value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(circulation_value):
    return sha256(encoded(circulation_value).encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class Edition:
    stream: str
    generation: int
    starts: int
    digest: str
    value: object

    @property
    def marker(self):
        return {'generation': self.generation, 'starts': self.starts, 'digest': self.digest}


SCHEMA = '''
CREATE TABLE IF NOT EXISTS edition_content (content_key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edition_clock (
    name TEXT NOT NULL, serial INTEGER NOT NULL, valid_from INTEGER NOT NULL,
    content_key TEXT NOT NULL REFERENCES edition_content(content_key), PRIMARY KEY(name, serial)
);
CREATE INDEX IF NOT EXISTS clock_as_of ON edition_clock(name, valid_from DESC, serial DESC);
CREATE TABLE IF NOT EXISTS drafts (
    draft_id TEXT PRIMARY KEY, base INTEGER NOT NULL, body TEXT NOT NULL,
    promoted INTEGER
);
CREATE TABLE IF NOT EXISTS receipts (
    principal TEXT NOT NULL, request_id TEXT NOT NULL, request_digest TEXT NOT NULL,
    result TEXT NOT NULL, PRIMARY KEY(principal, request_id)
);
CREATE TABLE IF NOT EXISTS actions (
    principal TEXT NOT NULL, action_id TEXT NOT NULL, request_id TEXT NOT NULL,
    item_id TEXT NOT NULL, kind TEXT NOT NULL, happened INTEGER NOT NULL, extra TEXT NOT NULL,
    PRIMARY KEY(principal, action_id)
);
CREATE INDEX IF NOT EXISTS actions_item ON actions(item_id, kind, happened);
CREATE TABLE IF NOT EXISTS slot_orders (
    principal TEXT NOT NULL, order_id TEXT NOT NULL, request_id TEXT NOT NULL,
    subject TEXT, receive_deadline INTEGER, spec_digest TEXT NOT NULL,
    status TEXT NOT NULL, receipt TEXT NOT NULL, created_at INTEGER NOT NULL,
    PRIMARY KEY(principal, order_id)
);
CREATE TABLE IF NOT EXISTS slot_holds (
    hold_id TEXT PRIMARY KEY,
    principal TEXT NOT NULL, order_id TEXT NOT NULL, request_id TEXT NOT NULL,
    cooler_code TEXT NOT NULL, tray_sets INTEGER NOT NULL,
    issued_at INTEGER NOT NULL, start_at INTEGER NOT NULL, ready_at INTEGER NOT NULL,
    sanitation_until INTEGER, early_reserved INTEGER NOT NULL, adjudication TEXT NOT NULL,
    state TEXT NOT NULL, returned_at INTEGER, sanitation_end INTEGER, return_action_id TEXT,
    UNIQUE(principal, order_id, cooler_code)
);
CREATE INDEX IF NOT EXISTS holds_cooler_state ON slot_holds(cooler_code, state);
CREATE INDEX IF NOT EXISTS holds_order ON slot_orders(principal, order_id);
CREATE TABLE IF NOT EXISTS cabinet_returns (
    principal TEXT NOT NULL, action_id TEXT NOT NULL, request_id TEXT NOT NULL,
    cooler_code TEXT NOT NULL, returned_at INTEGER NOT NULL,
    duration_seconds INTEGER NOT NULL, sanitation_end INTEGER NOT NULL,
    PRIMARY KEY(principal, action_id)
);
CREATE INDEX IF NOT EXISTS returns_cooler ON cabinet_returns(cooler_code, returned_at);
'''


class ChillLedger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = self._connect()
        try:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.executescript(SCHEMA)
        finally:
            connection.close()

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        return connection

    @contextmanager
    def transaction(self, writing=False):
        database = self._connect()
        try:
            request_lock = ('DEFERRED','IMMEDIATE')[writing]
            database.execute('BEGIN '+request_lock)
            accessor = ChillJournal(database)
            yield accessor
        finally:
            import sys

            try:
                if sys.exc_info()[0] is None:
                    database.commit()
                else:
                    database.rollback()
            finally:
                database.close()


class ChillJournal:
    def __init__(self, sql):
        self.sql = sql

    def edition(self, stream, *, at=None, generation=None):
        expressions = ['clock.name=?']
        args = [stream]
        if generation is not None:
            expressions.append('clock.serial=?')
            args.append(generation)
        elif at is not None:
            expressions.append('clock.valid_from<=?')
            args.append(at)
        market_shift_terms = ('SELECT clock.serial, clock.valid_from, clock.content_key, body.value '
                 'FROM edition_clock clock JOIN edition_content body USING(content_key) WHERE '
                 + ' AND '.join(expressions) + ' ORDER BY clock.valid_from DESC, clock.serial DESC LIMIT 1')
        rotation_result = self.sql.execute(market_shift_terms,args).fetchone()
        return Edition(stream,0,0,fingerprint(None),None) if rotation_result is None else Edition(
            stream,rotation_result[0],rotation_result[1],rotation_result[2],json.loads(rotation_result[3]))


    def append(self, stream, expected, effective, circulation_value):
        requested = whole(expected, 'expected_generation')
        boundary = whole(effective, 'effective_at')
        cabinet_catalog_previous = self.edition(stream)
        if cabinet_catalog_previous.generation != requested:
            raise Problem('stale_generation', f'{stream} head is {cabinet_catalog_previous.generation}', 409)
        if boundary < cabinet_catalog_previous.starts:
            raise Problem('regressed_effective_time', f'{stream} starts at {cabinet_catalog_previous.starts}', 409)
        raw = encoded(circulation_value)
        cooler_reference = sha256(raw.encode()).hexdigest()
        if (boundary,cooler_reference) == (cabinet_catalog_previous.starts,cabinet_catalog_previous.digest):
            return cabinet_catalog_previous
        self.sql.execute('INSERT OR IGNORE INTO edition_content (content_key,value) VALUES (?,?)',(cooler_reference,raw))
        cursor = self.sql.execute('INSERT INTO edition_clock VALUES (?,?,?,?) RETURNING serial,valid_from,content_key',
                                  (stream,requested+1,boundary,cooler_reference)).fetchone()
        return Edition(stream,cursor[0],cursor[1],cursor[2],circulation_value)

    def draft(self, cooler_reference, base, circulation_value):
        locker_card_payload = encoded(circulation_value)
        cabinet_catalog_row = self.sql.execute('SELECT * FROM drafts WHERE draft_id=?', (cooler_reference,)).fetchone()
        if cabinet_catalog_row:
            if (cabinet_catalog_row['base'], cabinet_catalog_row['body']) != (base, locker_card_payload):
                raise Problem('draft_conflict', cooler_reference, 409)
            return
        self.sql.execute('INSERT INTO drafts VALUES (?,?,?,NULL)', (cooler_reference, base, locker_card_payload))

    def prepared(self, cooler_reference):
        cabinet_catalog_row = self.sql.execute('SELECT * FROM drafts WHERE draft_id=?', (cooler_reference,)).fetchone()
        if cabinet_catalog_row is None:
            raise Problem('draft_missing', cooler_reference, 404)
        return cabinet_catalog_row['base'], json.loads(cabinet_catalog_row['body']), cabinet_catalog_row['promoted']

    def mark_promoted(self, cooler_reference, cabinet_catalog_version):
        self.sql.execute('UPDATE drafts SET promoted=? WHERE draft_id=?', (cabinet_catalog_version, cooler_reference))

    def receipt(self, keeper_principal, request_id):
        market_shift_terms = 'SELECT request_digest, result FROM receipts WHERE (principal, request_id) = (?, ?)'
        allocation_detail = self.sql.execute(market_shift_terms, (keeper_principal,request_id)).fetchone()
        if allocation_detail is None:
            return
        signature, locker_card_form = allocation_detail
        return signature,json.loads(locker_card_form)


    def save_receipt(self, keeper_principal, request_id, digest, rotation_result):
        sql = 'INSERT INTO receipts(principal,request_id,request_digest,result) VALUES(?,?,?,json(?))'
        self.sql.execute(sql, (keeper_principal,request_id,digest,encoded(rotation_result)))


    def action(self, keeper_principal, action_id):
        market_shift_terms = 'SELECT principal,action_id,request_id,item_id,kind,happened,extra FROM actions WHERE (principal,action_id)=(?,?)'
        item = self.sql.execute(market_shift_terms,(keeper_principal,action_id)).fetchone()
        return dict(item) if item is not None else None


    def save_action(self, keeper_principal, action_id, request_id, item_id, kind, happened, extra):
        sql = 'INSERT INTO actions(principal,action_id,request_id,item_id,kind,happened,extra) VALUES(?,?,?,?,?,?,json(?))'
        self.sql.execute(sql,(keeper_principal,action_id,request_id,item_id,kind,happened,encoded(extra)))
