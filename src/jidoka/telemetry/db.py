import hashlib
import json
import os
import sqlite3
from importlib import resources
from pathlib import Path

from jidoka.telemetry.base import clean
from jidoka.workspace import jidoka_home

SCHEMA_VERSION = '3'
SCHEMA_FILES = ('schema.sql', 'canonical.sql')
ADDED_COLUMNS = (
    ('session', 't3_thread_id', 'TEXT'),
    ('work_item', 'repo_key', 'TEXT'),
    ('work_item', 'head_branch', 'TEXT'),
    ('work_item', 'head_sha', 'TEXT'),
)
DATABASES = ('sessions', 'raw')


def data_dir() -> Path:
    if os.environ.get('JIDOKA_DATA_DIR'):
        return Path(os.environ['JIDOKA_DATA_DIR'])
    return jidoka_home()


def db_path(name: str = 'sessions') -> Path:
    return data_dir() / f'{name}.db'


def schema_text() -> str:
    return ''.join(resources.files('jidoka.telemetry').joinpath(n).read_text() for n in SCHEMA_FILES)


def _upgrade_defect_escape_table(c: sqlite3.Connection) -> None:
    """Rebuild legacy defect_escape table when its CHECK constraint predates 'post_merge_fix'."""
    row = c.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'defect_escape'"
    ).fetchone()
    if not row or not row[0] or 'post_merge_fix' in row[0]:
        return
    c.execute('''
        CREATE TABLE defect_escape__new (
          id                 INTEGER PRIMARY KEY,
          work_item_id       INTEGER NOT NULL REFERENCES work_item(id),
          detected_at        INTEGER NOT NULL,
          severity           TEXT,
          source             TEXT NOT NULL CHECK (source IN ('integration', 'hotfix', 'incident', 'post_merge_fix')),
          discovery_delay_ms INTEGER,
          UNIQUE (work_item_id, source, detected_at)
        )
    ''')
    c.execute('''
        INSERT INTO defect_escape__new(id, work_item_id, detected_at, severity, source, discovery_delay_ms)
        SELECT id, work_item_id, detected_at, severity, source, discovery_delay_ms
        FROM defect_escape
    ''')
    c.execute('DROP TABLE defect_escape')
    c.execute('ALTER TABLE defect_escape__new RENAME TO defect_escape')


def migrate(c: sqlite3.Connection) -> None:
    """Bring a fresh or legacy session-db database to the current schema without touching existing rows.

    Skipped when the stored schema digest matches, so concurrent readers never see views dropped and
    recreated; when it runs, the whole script is one transaction.
    """
    script = schema_text()
    digest = hashlib.sha1(script.encode()).hexdigest()
    has_meta = c.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
    if has_meta and c.execute("SELECT value FROM meta WHERE key = 'schema_sha1'").fetchone() == (digest,):
        c.execute('CREATE TABLE IF NOT EXISTS raw.event_raw (event_id INTEGER PRIMARY KEY, data BLOB NOT NULL)')
        return
    c.execute('BEGIN IMMEDIATE')
    try:
        for table, column, decl in ADDED_COLUMNS:
            cols = {r[1] for r in c.execute(f'PRAGMA table_info({table})')}
            if cols and column not in cols:
                c.execute(f'ALTER TABLE {table} ADD COLUMN {column} {decl}')
        _upgrade_defect_escape_table(c)
        for statement in split_statements(script):
            c.execute(statement)
        c.executemany('INSERT OR REPLACE INTO meta VALUES (?, ?)',
                      [('schema_version', SCHEMA_VERSION), ('schema_sha1', digest)])
    except BaseException:
        c.execute('ROLLBACK')
        raise
    c.execute('COMMIT')


def split_statements(script: str) -> list[str]:
    out, buf = [], ''
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf)
            buf = ''
    return out


class DB:
    def __init__(self, path, raw_path):
        self.c = sqlite3.connect(path, isolation_level=None, timeout=10.0)
        for p in ('busy_timeout=10000', 'journal_mode=WAL', 'synchronous=NORMAL', 'foreign_keys=OFF',
                  'temp_store=MEMORY', 'cache_size=-200000'):
            self.c.execute('PRAGMA ' + p)
        self.c.execute('ATTACH DATABASE ? AS raw', (raw_path,))
        self.c.execute('PRAGMA raw.journal_mode=WAL')
        migrate(self.c)
        self.dims = {}
        self.blobs = {}
        self.sql = {}

    def begin(self):
        return self.c.execute('BEGIN IMMEDIATE')

    def get_meta(self, key: str) -> str | None:
        return self.one('SELECT value FROM meta WHERE key = ?', (key,))

    def set_meta(self, key: str, value: str) -> None:
        self.x('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', (key, value))

    def x(self, sql, args=()):
        try:
            return self.c.execute(sql, args)
        except UnicodeEncodeError:
            return self.c.execute(sql, [clean(a) for a in args])

    def one(self, sql, args=()):
        r = self.x(sql, args).fetchone()
        return r[0] if r else None

    def ins(self, table, row, mode='INSERT OR IGNORE'):
        """Insert; return new rowid, or None if ignored."""
        keys = tuple(row)
        sk = (table, keys, mode)
        sql = self.sql.get(sk)
        if sql is None:
            sql = f'{mode} INTO {table}({",".join(keys)}) VALUES({",".join("?" * len(keys))})'
            self.sql[sk] = sql
        cur = self.x(sql, tuple(row.values()))
        return cur.lastrowid if cur.rowcount else None

    def dim(self, table, **cols):
        key = (table, tuple(cols.items()))
        i = self.dims.get(key)
        if i is None:
            i = self.ins(table, cols)
            if i is None:
                where = ' AND '.join(f'{k} = ?' for k in cols)
                i = self.one(f'SELECT id FROM {table} WHERE {where}', tuple(cols.values()))
            self.dims[key] = i
        return i

    def blob(self, text):
        if text is None:
            return None
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
        text = clean(text)
        h = hashlib.sha1(text.encode('utf-8')).digest()
        i = self.blobs.get(h)
        if i is None:
            i = self.ins('blob', {'sha1': h, 'length': len(text), 'text': text})
            if i is None:
                i = self.one('SELECT id FROM blob WHERE sha1 = ?', (h,))
            self.blobs[h] = i
        return i

    def model(self, provider, name):
        return self.dim('model', provider=provider, name=name) if name else None

    def tool(self, source_id, name, namespace='', is_mcp=0):
        return self.dim('tool', source_id=source_id, namespace=namespace or '', name=name, is_mcp=is_mcp)

    def workdir(self, path):
        return self.dim('workdir', path=path) if path else None

